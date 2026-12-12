"""Reader for kev_agent/bpf/kev_trace.bpf.c: per-thread kernel counters plus wakeup/run histograms,
sleep kinds, migrations and who woke each thread. TraceSampler.groups() returns the same keys as
kev_agent.TaskSampler.groups() plus the extra ones, per program name, over the last window."""
import os, struct, time

PIN = "/run/kev_bpf/trace/kt_tasks"
NB, NH, NW = 24, 4, 3
H_WAKE, H_REQ, H_RUN, H_WORK = range(4)
# struct rec: base (as kev_tasks) then struct tr
BASE = "IIIiII7Q16s"
TR = f"QQQIiQQQ{NW}Q16s{NH * NB}I"
REC = struct.Struct("<" + BASE + TR)    # 576 bytes, no padding (checked against BTF)
SKIP = ("kev_agent.py", "python3")
ZERO = {"c": (0,) * 13, "h": [[0] * NB for _ in range(NH)]}


def available():
    return os.access(PIN, os.R_OK)


def bucket_hi_us(b):
    """Upper edge of bucket b in microseconds."""
    return 2 ** (b + 10) / 1e3


def quantile(h, q):
    """Upper edge (us) of the bucket holding the q quantile of histogram h, or None if empty."""
    n = sum(h)
    if not n:
        return None
    k, c = q * n, 0
    for b, x in enumerate(h):
        c += x
        if c >= k:
            return bucket_hi_us(b)
    return bucket_hi_us(NB - 1)


def read():
    with open(PIN, "rb") as f:
        buf = f.read()
    t = time.monotonic()
    out = {}
    for v in REC.iter_unpack(buf[:len(buf) - len(buf) % REC.size]):
        (tid, tgid, flags, nice, state, _pad, run, wait, slices, vol, invol, ut, st, comm,
         _ready, _run_ts, _acc, _kind, _cpu, sl_s, sl_d, mig, w0, w1, w2, other, *hist) = v
        out[tid] = dict(tgid=tgid, name=comm.split(b"\0", 1)[0].decode(errors="replace"),
                        kthread=bool(flags & 0x200000), nice=nice, state=state,
                        c=(run, wait, slices, vol, invol, ut, st, sl_s, sl_d, mig, w0, w1, w2),
                        other=other.split(b"\0", 1)[0].decode(errors="replace"),
                        h=[hist[i * NB:(i + 1) * NB] for i in range(NH)])
    return t, out


class TraceSampler:
    def __init__(self):
        self.prev = read()

    def window(self):
        """Read again; return per-thread deltas over the window since the last read."""
        t, cur = read()
        t0, old = self.prev
        self.prev = (t, cur)
        dt = t - t0
        th = {}
        for tid, x in cur.items():
            if x["name"] in SKIP:
                continue
            # not in the last read: born since, so its counters started at zero
            o = old.get(tid) or ZERO
            d = [b - a for a, b in zip(o["c"], x["c"])]
            h = [[b - a for a, b in zip(ho, hn)] for ho, hn in zip(o["h"], x["h"])]
            if d[2] > 0:
                th[tid] = dict(x, d=d, dh=h)
        return dt, th

    def groups(self, dt=None, th=None):
        if th is None:
            dt, th = self.window()
        by = {}
        for x in th.values():
            by.setdefault((x["name"], x["kthread"]), []).append(x)
        med = lambda l: sorted(l)[len(l) // 2]
        out = []
        for (name, kthread), ts in by.items():
            D = lambda i: [x["d"][i] for x in ts]
            run, wait, sl, vol, invol = D(0), D(1), D(2), D(3), D(4)
            H = [[sum(x["dh"][k][b] for x in ts) for b in range(NB)] for k in range(NH)]
            wk = [sum(D(10)), sum(D(11)), sum(D(12))]
            nw = max(sum(wk), 1)
            others = {}
            for x in ts:
                if x["d"][11] and x["other"]:
                    others[x["other"]] = others.get(x["other"], 0) + x["d"][11]
            g = {
                "name": name, "kthread": kthread, "threads": len(ts),
                "nice": med([x["nice"] for x in ts]),
                "cpu_pct": round(sum(100 * r / 1e9 / dt for r in run), 2),
                "sys_share": round(sum(D(6)) / max(sum(D(5)) + sum(D(6)), 1), 2),
                "sleeps_per_s": round(sum(vol) / dt, 1),
                "preempted_per_s": round(sum(invol) / dt, 1),
                "switches_per_s_thread": round(med([s / dt for s in sl]), 1),
                "run_us": round(med([r / s / 1e3 for r, s in zip(run, sl)]), 1),
                "wait_us": round(med([w / s / 1e3 for w, s in zip(wait, sl)]), 1),
                "work_us": (lambda v: round(med(v), 1) if v else None)(
                    [r / v / 1e3 for r, v in zip(run, vol) if v]),
                "never_sleep": sum(v == 0 for v in vol),
                "spread": round(max(run) / max(med(run), 1), 2),
                # new, from the tracepoints
                "wake_p50_us": quantile(H[H_WAKE], .5), "wake_p99_us": quantile(H[H_WAKE], .99),
                "requeue_p50_us": quantile(H[H_REQ], .5), "requeue_p99_us": quantile(H[H_REQ], .99),
                "run_p50_us": quantile(H[H_RUN], .5), "run_p99_us": quantile(H[H_RUN], .99),
                "work_p10_us": quantile(H[H_WORK], .1), "work_p50_us": quantile(H[H_WORK], .5),
                "work_p90_us": quantile(H[H_WORK], .9),
                "sleep_d_share": round(sum(D(8)) / max(sum(D(7)) + sum(D(8)), 1), 2),
                "migrations_per_s": round(sum(D(9)) / dt, 1),
                "woken_same": round(wk[0] / nw, 2), "woken_other": round(wk[1] / nw, 2),
                "woken_kernel": round(wk[2] / nw, 2),
                "woken_by": max(others, key=others.get) if others else None,
                "hist": H,
            }
            out.append(g)
        return sorted(out, key=lambda g: -g["cpu_pct"])
