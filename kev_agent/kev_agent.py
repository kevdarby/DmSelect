#!/usr/bin/env python3
"""kev_agent: every few seconds, describe what the threads are doing and switch scx_kev
to the scheduler policy a decision model picks. Each decision is appended to a JSONL log.

Default format (the one that tested best offline): per-group numbers including the
wait for a CPU, a whole-system line, the goal, and one yes/no question per policy.

    ./kev_agent.py                                   # Jev, runtime goal; needs scx_kev running
    ./kev_agent.py --goal tail --target cyclictest   # name the program whose latency counts
    ./kev_agent.py --ask h2o --dry-run               # local H2O, ask but don't switch
    ./kev_agent.py --old                             # the original one-question format
"""
import argparse
import json
import os
import socket
import struct
import time
import urllib.request

ENDPOINT = os.environ.get("KEV_OLD_URL", "http://localhost:8008/v1/systemone")
SCX_KEV_SOCK = "/run/scx_kev.sock"

# Short descriptions, in the style of the example in the project proposal.
POLICIES = {
    "fifo": "Simple global FIFO, long time slices",
    "local": "Run waking tasks on an idle CPU right away",
    "short": "Global FIFO, short time slices",
    "cosmos": "General purpose, throughput-oriented",
    # "flash" is disabled in scx_kev (cargo feature "flash"); bpfland takes its place.
    "bpfland": "Latency-oriented",
}


def read_cpu():
    with open("/proc/stat") as f:
        for line in f:
            if line.startswith("cpu "):
                v = list(map(int, line.split()[1:]))
                idle, iowait = v[3], v[4]
                return sum(v), idle + iowait, iowait
    raise RuntimeError("no cpu line in /proc/stat")


def read_stat(key):
    with open("/proc/stat") as f:
        for line in f:
            if line.startswith(key + " "):
                return int(line.split()[1])
    return 0


def snapshot():
    total, idle, iowait = read_cpu()
    return {"t": time.monotonic(), "total": total, "idle": idle, "iowait": iowait,
            "ctxt": read_stat("ctxt")}


class TaskSampler:
    """Runnable (R) and blocked (D) threads per program name.

    Reads /proc a few threads at a time while the agent waits for its next poll.
    Listing every thread at once (as `ps` does) needs many time slices, which under
    load delayed decisions by more than 10 seconds.
    """
    CHUNK = 24      # threads to read per step
    PAUSE = 0.05    # seconds between steps
    SKIP = ("kev_agent.py", "python3")

    def __init__(self):
        self.seen = {}      # tid -> (name, state), from the current and last pass
        self.fresh = {}     # the pass in progress
        self.pids = []
        self.tids = []      # "pid/task/tid" still to read
        self.passes = 0
        self.last = {}      # tid -> newest cumulative counters (time, ...)
        self.rates = {}     # tid -> (name, what it did between its last two reads)
        self.pass_seen = set()

    def step(self):
        for _ in range(self.CHUNK):
            if not self.tids and not self._next_pid():
                self.seen, self.fresh = self.fresh, {}
                self.passes += 1
                # forget threads that this pass did not find any more
                for t in list(self.last):
                    if t not in self.pass_seen:
                        del self.last[t]
                        self.rates.pop(t, None)
                self.pass_seen = set()
                self.pids = [d for d in os.listdir("/proc") if d.isdigit()]
                return
            if self.tids:
                self._read(self.tids.pop())

    def _next_pid(self):
        if not self.pids:
            return False
        pid = self.pids.pop()
        try:
            self.tids = [f"{pid}/task/{t}" for t in os.listdir(f"/proc/{pid}/task")]
        except OSError:
            pass    # exited
        return True

    def _read(self, tid):
        try:
            with open(f"/proc/{tid}/stat", "rb") as f:
                stat = f.read()
        except OSError:
            return
        name = stat[stat.index(b"(") + 1:stat.rindex(b")")].decode(errors="replace")
        fields = stat[stat.rindex(b")") + 2:].split()
        self.fresh[tid] = (name, fields[0].decode())
        self._counters(tid, name, fields)

    def _counters(self, tid, name, fields):
        """Update the thread's rates. All of it comes from the kernel's own counters,
        so a thread that is asleep when it is read still shows what it did."""
        if name in self.SKIP:
            return
        self.pass_seen.add(tid)
        try:
            with open(f"/proc/{tid}/schedstat", "rb") as f:
                run, wait, slices = map(int, f.read().split())
            with open(f"/proc/{tid}/status", "rb") as f:
                st = f.read()
        except (OSError, ValueError):
            return
        i = st.index(b"\nvoluntary_ctxt_switches:")
        vol, invol = (int(x.split()[1]) for x in st[i + 1:].split(b"\n")[:2])
        now = (time.monotonic(), run, wait, slices, vol, invol,
               int(fields[11]), int(fields[12]))       # utime, stime (ticks)
        old = self.last.get(tid)
        self.last[tid] = now
        if old and now[0] - old[0] > 0.2:
            kthread = bool(int(fields[6]) & 0x200000)   # PF_KTHREAD
            self.rates[tid] = (name, kthread, int(fields[16])) + tuple(
                b - a for a, b in zip(old, now))        # nice, then the deltas

    def groups(self, wakes=None):
        """Per program name (the name is only a grouping key): what its threads did.
        Medians are over the group's threads that ran; times are in microseconds.
        wakes: WakeStats.read(), to add who-woke-whom shares per group."""
        by, wk = {}, {}
        for key, (name, kthread, nice, dt, run, wait, slices, vol, invol, ut, st) in self.rates.items():
            if slices > 0:
                by.setdefault((name, kthread), []).append(
                    (dt, run, wait, slices, vol, invol, ut, st, nice))
                w = wakes and wakes.get(int(str(key).rsplit("/", 1)[-1]))
                if w:
                    wk.setdefault((name, kthread), []).append(w)
        med = lambda l: sorted(l)[len(l) // 2]
        out = []
        for (name, kthread), th in by.items():
            out.append({
                "name": name, "kthread": kthread, "threads": len(th),
                "nice": med([t[8] for t in th]),
                # one CPU = 100
                "cpu_pct": round(sum(100 * t[1] / 1e9 / t[0] for t in th), 2),
                "sys_share": round(sum(t[7] for t in th) / max(sum(t[6] + t[7] for t in th), 1), 2),
                "sleeps_per_s": round(sum(t[4] / t[0] for t in th), 1),
                "preempted_per_s": round(sum(t[5] / t[0] for t in th), 1),
                "switches_per_s_thread": round(med([t[3] / t[0] for t in th]), 1),
                "run_us": round(med([t[1] / t[3] / 1e3 for t in th]), 1),
                "wait_us": round(med([t[2] / t[3] / 1e3 for t in th]), 1),
                # work done per time it goes to sleep; None: it never sleeps
                "work_us": (lambda v: round(med(v), 1) if v else None)(
                    [t[1] / t[4] / 1e3 for t in th if t[4]]),
                "never_sleep": sum(t[4] == 0 for t in th),
                # how uneven the threads are: max/median CPU use
                "spread": round(max(t[1] / t[0] for t in th) / max(med([t[1] / t[0] for t in th]), 1), 2),
                **WakeStats.summary(wk.get((name, kthread)), getattr(wakes, "dt", None)),
            })
        return sorted(out, key=lambda g: -g["cpu_pct"])

    def wait_until(self, when):
        """Sample until `when` (monotonic time)."""
        while (left := when - time.monotonic()) > 0:
            time.sleep(min(self.PAUSE, left))
            if time.monotonic() < when:
                self.step()

    def counts(self):
        run, blk = {}, {}
        # What this pass has read so far replaces the same threads in the last one.
        for name, state in {**self.seen, **self.fresh}.values():
            if name in self.SKIP:
                continue
            if state == "R":
                run[name] = run.get(name, 0) + 1
            elif state == "D":
                blk[name] = blk.get(name, 0) + 1
        return run, blk


def describe(prev, cur, prefer, counts):
    """e.g. "16 fibo tasks, 2 hackbench tasks (3 blocked on I/O). 0% iowait. 1.2k ctx-switches/s." """
    dt = max(cur["t"] - prev["t"], 1e-3)
    dtot = max(cur["total"] - prev["total"], 1)
    iowait = 100.0 * (cur["iowait"] - prev["iowait"]) / dtot
    ctx_rate = (cur["ctxt"] - prev["ctxt"]) / dt
    run, blk = counts
    names = sorted(set(run) | set(blk), key=lambda c: -(run.get(c, 0) + blk.get(c, 0)))[:4]
    parts = []
    for c in names:
        s = f"{run.get(c, 0)} {c} tasks"
        if blk.get(c):
            s += f" ({blk[c]} blocked on I/O)"
        parts.append(s)
    text = (", ".join(parts) if parts else "System idle") + "."
    text += f" {iowait:.0f}% iowait. {ctx_rate / 1000:.1f}k ctx-switches/s."
    if prefer:
        text += f" User: {prefer}."
    return text


# ---- the format that tested best offline (Dec 2026) -------------------------------
# One yes/no question per policy (no option order to be biased by), the goal stated, each
# group's numbers plus its wait for a CPU, a whole-system line, and the program whose
# responses count always shown and named in the tail goal.

# When to choose each policy: the descriptions tested offline plus one sentence per policy for the tail goal,
# chosen on all earlier tests and confirmed on the held-out tests (5 Dec 2026). The same text for every goal.
WHEN = {
    "cosmos": "Choose when some threads compute without sleeping and others do jobs of a millisecond or more, or when more "
              "computing threads than CPUs must wait for each other. Avoid when threads run only microseconds next to "
              "threads that never sleep, and when threads constantly hand over or yield. "
              "For the slowest responses: choose when the responding threads work about a millisecond per request next to threads that never sleep.",
    "bpfland": "Choose when threads that run only microseconds must wake quickly while other threads keep the CPUs busy, or when "
               "threads constantly lock, hand over or yield. Avoid when many threads each work for milliseconds, "
               "and when two threads take turns waking each other (each sleeps right after waking the other). "
               "For the slowest responses: choose when the responding threads work only microseconds next to threads that never sleep or compute for milliseconds.",
    "short": "Choose when no thread computes without sleeping: many threads that each work for milliseconds per request, or "
             "threads that pass short messages. Avoid when threads that never sleep share the CPUs. "
             "For the slowest responses: choose when the responding threads work about a millisecond per request and nothing computes without sleeping.",
    "nest": "Choose to keep work on few CPUs so that the others can sleep, or when a brief thread must wake quickly among "
            "very many message-passing threads. Avoid when threads that never sleep share the CPUs with brief ones. "
            "For the slowest responses: choose when the responding threads work only microseconds next to very many threads that each work only microseconds.",
    "beerland": "Choose when a brief thread must wake quickly among computing threads that stop often to wait for each other. "
                "Avoid when threads pass messages, hand over or yield constantly. "
                "For the slowest responses: choose when the responding threads work only microseconds next to more computing threads than CPUs that wait for each other.",
    # handoff pairing (scx_kev pair, 8 Dec): written before its held-out set was recorded
    # 10 Dec, with short off the menu: outside a pair it is a plain queue, so it also takes short's old cases
    "pair": ("Choose when two threads take turns: each wakes the other thousands of times per second, does only "
             "microseconds of work, and goes straight to sleep after waking it (its threads are mostly woken by the "
             "thread they woke last, and almost never keep working after waking another), whether the CPUs are idle or "
             "busy with threads that never sleep. Avoid when a thread keeps working after it wakes another, even if "
             "only part of the time: they then share one CPU and cannot work at once. Also avoid when three or more "
             "threads pass work along in a chain, or when many threads wake many others: then it is a plain first-come "
             "queue with long slices, and threads that run only microseconds wait a long time next to threads that "
             "never sleep. Outside such a pair it is that plain first-come queue, so also choose it when no thread "
             "computes without sleeping: many threads that each work for milliseconds per request, or threads that pass "
             "short messages. For the slowest responses: choose when the responding threads form such a turn-taking "
             "pair, or work about a millisecond per request and nothing computes without sleeping."),
}
# The menu the agent chooses from by default (10 Dec): the four upstream policies and pair. short keeps its
# description for older scoring scripts, but is off the menu.
MENU = ["cosmos", "bpfland", "beerland", "nest", "pair"]
GOALS = {"runtime": "Goal: finish all the work in as little total time as possible.",
         "tail": "Goal: keep the slowest 1% of responses as fast as possible, even if total work slows down."}
MODELS = {   # name -> (endpoint, model, file holding the API key or None)
    "jev": ("https://api.typesafe.ai/v1/systemone", "jev-latest", os.environ.get("JEV_KEY_FILE", "~/.config/jev/key")),
    "h2o": (os.environ.get("H2O_URL", "http://localhost:8009/v1/systemone"), "kev-latest", None),
    "rule": None,   # no model: the simple rule below
}


def rule(groups):
    """The 3-case rule that scored best on the held-out tests (offline),
    on the busy user-space groups: microsecond workers -> bpfland, a group that never sleeps -> cosmos,
    8+ threads all working >= 1 ms per wakeup -> short, else cosmos."""
    gs = [g for g in groups if not g["kthread"] and (g["cpu_pct"] >= 5 or g["sleeps_per_s"] >= 300)]
    work = lambda g: g["cpu_pct"] * 1e4 / g["sleeps_per_s"] if g["sleeps_per_s"] >= 1 else None
    ws = [work(g) for g in gs if work(g)]
    if ws and min(ws) < 100:
        return "bpfland"
    if any(not work(g) for g in gs):
        return "cosmos"
    # 11 Dec: short is off the menu; pair is the plain first-come queue on it (the same kind of policy outside a pair)
    return RULE_SHORT if gs and min(ws) >= 1000 and sum(g["threads"] for g in gs) >= 8 else "cosmos"


RULE_SHORT = "pair"


class Wakes(dict):
    """WakeStats.read(): {tid: counter deltas}, and dt, the seconds they cover."""
    dt = None


class WakeStats:
    """Who woke whom, per thread, from scx_kev's kev_wakes task iterator (pinned while scx_kev
    runs). Counts only wake-ups scx_kev saw in select_cpu, whatever its policy."""
    PIN = "/run/kev_bpf/wakes"
    # struct kev_wake_rec in scx_kev main.bpf.c: tid, pad, woken, same, back, woke, slept
    REC = struct.Struct("<II5Q")

    def __init__(self):
        self.last, self.t = {}, None

    @classmethod
    def available(cls):
        return os.access(cls.PIN, os.R_OK)

    def read(self):
        """{tid: (woken, same, back, woke, slept)} since the last read; .dt: seconds covered."""
        try:
            with open(self.PIN, "rb") as f:
                buf = f.read()
        except OSError:
            return Wakes()
        t = time.monotonic()
        cur = {r[0]: r[2:] for r in self.REC.iter_unpack(buf[:len(buf) - len(buf) % self.REC.size])}
        out = Wakes({tid: tuple(b - a for a, b in zip(self.last[tid], c)) for tid, c in cur.items()
                     if tid in self.last})
        out.dt = t - self.t if self.t else None
        self.last, self.t = cur, t
        return out if out.dt else Wakes()

    @staticmethod
    def summary(rows, dt):
        """Group fields from its threads' counters: wake-ups per second (dt: seconds the counters
        cover) and the shares state_text shows."""
        if not rows or not dt:
            return {}
        woken, same, back, woke, slept = (sum(r[i] for r in rows) for i in range(5))
        return {"woken_n": woken, "woke_n": woke,
                "woken_per_s": round(woken / dt, 1), "woken_same": round(same / max(woken, 1), 3),
                "woken_back": round(back / max(woken, 1), 3), "woke_per_s": round(woke / dt, 1),
                "woke_slept": round(slept / max(woke, 1), 3)}


class BpfSampler(TaskSampler):
    """The same per-thread counters as TaskSampler, read in one pass from the kev_tasks BPF
    task iterator (kev_agent/bpf, pinned by bpf/pin.sh) instead of three /proc files per
    thread: about 0.2 ms for every thread on the system, so it can read on demand."""
    PIN = "/run/kev_bpf/tasks"
    # struct kev_task_rec in bpf/kev_tasks.bpf.c: tid, tgid, flags, nice, state, pad,
    # run_ns, wait_ns, slices, nvcsw, nivcsw, utime_ns, stime_ns, comm[16]
    REC = struct.Struct("<IIIiII7Q16s")
    STATE = {0: "R", 2: "D"}

    @classmethod
    def available(cls):
        return os.access(cls.PIN, os.R_OK)

    def read(self):
        """One pass: refresh every thread's rates against its previous read."""
        with open(self.PIN, "rb") as f:
            buf = f.read()
        t = time.monotonic()
        seen = {}
        for (tid, _tgid, flags, nice, state, _pad, run, wait, slices, vol, invol, ut, st,
             comm) in self.REC.iter_unpack(buf[:len(buf) - len(buf) % self.REC.size]):
            name = comm.split(b"\0", 1)[0].decode(errors="replace")
            seen[tid] = (name, self.STATE.get(state, "S"))
            if name in self.SKIP:
                continue
            # utime/stime in ns here, ticks in /proc: only their ratio (sys_share) is used
            now = (t, run, wait, slices, vol, invol, ut, st)
            old = self.last.get(tid)
            self.last[tid] = now
            if old and now[0] - old[0] > 0.2:
                self.rates[tid] = (name, bool(flags & 0x200000), nice) + tuple(
                    b - a for a, b in zip(old, now))
        for tid in list(self.last):
            if tid not in seen:
                del self.last[tid]
                self.rates.pop(tid, None)
        self.seen, self.fresh = seen, {}
        self.passes += 1

    def step(self):
        pass

    def wait_until(self, when):
        """Sleep until `when`, then read once, so the rates cover exactly the last poll."""
        left = when - time.monotonic()
        if left > 0:
            time.sleep(left)
        self.read()


def make_sampler():
    """BpfSampler when the iterator is pinned, else the /proc TaskSampler."""
    if BpfSampler.available():
        s = BpfSampler()
        s.read()    # baseline, so the first poll already has rates
        return s
    return TaskSampler()


def read_system():
    """Whole-system counters (the same keys bench/oracle records as "raw")."""
    s = {"t": time.monotonic()}
    with open("/proc/stat") as f:
        for line in f:
            p = line.split()
            if p[0] == "cpu":
                s["cpu"] = list(map(int, p[1:9]))
            elif p[0] in ("processes", "procs_running"):
                s[p[0]] = int(p[1])
    with open("/proc/pressure/cpu") as f:
        s["psi_cpu"] = int(f.read().split("total=")[1].split()[0])
    delay = slices = 0
    with open("/proc/schedstat") as f:
        for line in f:
            if line.startswith("cpu"):
                p = line.split()
                delay += int(p[8]); slices += int(p[9])
    s["rq_delay_ns"], s["rq_slices"] = delay, slices
    return s


def _us(x):
    return f"{x:.0f} us" if x < 1000 else f"{x / 1000:.1f} ms"


# Wake-ups a group needs in the interval before the state shows who woke whom: a count, not a rate,
# because a pair the policy starves wakes only a few hundred times a second (stage 3, 8 Dec).
WAKE_MIN = 50
wake_n = lambda g, k: g.get(f"{k}_n", g.get(f"{k}_per_s", 0) * 3)    # older records (8 Dec): rate x 3 s


def state_text(groups, a, b, goal=None, target=None, ncpu=None):
    """The state in the tested format. groups: TaskSampler.groups(); a, b: read_system()
    before and after; goal: "runtime", "tail" or None; target: program name whose responses
    count (always shown, and named in the tail goal)."""
    ncpu = ncpu or os.cpu_count()
    # busy groups, and starved ones: a group that gets almost no CPU but whose threads together
    # spend a quarter of a CPU or more waiting for one, trying to run 100+ times/s, would otherwise
    # be invisible exactly when the policy is failing it (the run rate keeps out idle daemons that
    # only look starved)
    starved = lambda g: (g["threads"] * g["switches_per_s_thread"] >= 100
                         and g["threads"] * g["switches_per_s_thread"] * g["wait_us"] / 1e6 >= .25)
    shown = [g for g in groups if not g["kthread"] and g["name"] not in TaskSampler.SKIP
             and (g["cpu_pct"] >= 5 or g["sleeps_per_s"] >= 300 or starved(g))][:7]
    if target and not any(g["name"] == target for g in shown):
        shown += [g for g in groups if g["name"] == target][:1]
    parts, letter = [], {}
    for i, g in enumerate(shown):
        L = "ABCDEFGH"[i]; letter[g["name"]] = L
        work = g["cpu_pct"] * 1e4 / g["sleeps_per_s"] if g["sleeps_per_s"] >= 1 else None
        run = g["cpu_pct"] * 1e4 / max(g["sleeps_per_s"] + g["preempted_per_s"], .1)
        s = f"Group {L}: {g['threads']} threads using {g['cpu_pct'] / 100:.2f} of {ncpu} CPUs, "
        s += f"each sleeps after {_us(work)} of work" if work else "never sleeping"
        s += (f", runs {_us(run)} at a time, preempted {g['preempted_per_s'] / g['threads']:.0f} times/s per thread"
              f", waits {_us(g['wait_us'])} for a CPU each time it is ready.")
        if wake_n(g, "woken") >= WAKE_MIN:     # who woke whom (scx_kev's wake-up counters)
            s += (f" Its threads are woken {g['woken_per_s'] / g['threads']:.0f} times/s each: "
                  f"{100 * g['woken_same']:.0f}% of the time by the same thread as the time before, "
                  f"{100 * g['woken_back']:.0f}% by the thread they themselves woke last.")
            if wake_n(g, "woke") >= WAKE_MIN:
                # in the words of pair's description: Jev read "sleeps within 20 us 50% of the time" as
                # turn-taking (stage 3); say how often it keeps working instead
                s += (f" After waking another thread, a thread goes straight to sleep {100 * g['woke_slept']:.0f}% "
                      f"of the time and keeps working {100 - 100 * g['woke_slept']:.0f}% of the time.")
        parts.append(s)
    dt = max(b["t"] - a["t"], 1e-3)
    d = [y - x for x, y in zip(a["cpu"], b["cpu"])]
    hidden = (sum(d) - d[3] - d[4]) / 100 / dt - sum(g["cpu_pct"] for g in groups) / 100
    if hidden > .3:     # processes that live too briefly to be read twice
        parts.append(f"Short-lived processes ({(b['processes'] - a['processes']) / dt:.0f} started/s) use {hidden:.1f} more CPUs.")
    psi = (b["psi_cpu"] - a["psi_cpu"]) / 1e6 / dt
    rq = (b["rq_delay_ns"] - a["rq_delay_ns"]) / max(b["rq_slices"] - a["rq_slices"], 1) / 1e3
    parts.append(f"Whole system: some task was waiting for a CPU {100 * min(psi, 1):.0f}% of the time, a ready thread waited "
                 f"{_us(rq)} on average, {b['procs_running']} threads ready to run on {ncpu} CPUs.")
    if goal == "tail" and target in letter:
        parts.append(f"Goal: keep the slowest 1% of Group {letter[target]}'s responses as fast as possible, even if total work slows down.")
    elif goal:
        parts.append(GOALS[goal])
    return " ".join(parts)


def ask_yesno(model, state, policies, timeout=30):
    """One request, one yes/no question per policy. Returns ({policy: P(yes)}, response)."""
    endpoint, name, keyfile = MODELS[model]
    h = {"content-type": "application/json"}
    if keyfile:
        with open(os.path.expanduser(keyfile)) as f:
            h["Authorization"] = "Bearer " + f.read().strip()
    q = {p: {"type": "noul", "instructions": f"Is {p} the best scheduler for this? {p}: {WHEN[p]}"} for p in policies}
    req = urllib.request.Request(endpoint, json.dumps({"state": state, "model": name, "questions": q}).encode(), h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        r = json.load(resp)
    return {p: r["answers"][p]["noul"] for p in policies}, r


def ask_kev(endpoint, model, state, timeout, policies):
    body = {
        "state": state,
        "model": model,
        "questions": {
            "scheduler": {"type": "choice",
                          "instructions": "Best scheduler?",
                          "criteria": {k: POLICIES[k] for k in policies}},
            "switch_now": {"type": "noul",
                           "instructions": "Worth switching now?"},
        },
    }
    req = urllib.request.Request(endpoint, data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def scx_kev(cmd):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(SCX_KEV_SOCK)
    s.sendall((cmd + "\n").encode())
    reply = s.makefile().readline().strip()
    s.close()
    return reply


def current_policy():
    reply = scx_kev("status")  # "ok policy=cosmos (3) ..."
    return reply.split("policy=", 1)[1].split()[0] if "policy=" in reply else None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--interval", type=float, default=3.0, help="seconds between decisions")
    ap.add_argument("--ask", choices=list(MODELS), default="jev", help="decision model (default jev)")
    ap.add_argument("--first", type=float, default=1.0,
                    help="seconds before the first decision (default 1; at most --interval)")
    ap.add_argument("--goal", choices=list(GOALS), default="runtime")
    ap.add_argument("--target", default="", help="program whose response times count (named in the tail goal)")
    ap.add_argument("--confirm", type=int, default=2,
                    help="switch only after the same new policy wins this many polls in a row")
    ap.add_argument("--log", default="kev_decisions.jsonl")
    ap.add_argument("--count", type=int, default=0, help="stop after N decisions (0: forever)")
    ap.add_argument("--dry-run", action="store_true", help="ask but do not switch")
    ap.add_argument("--policies", default=",".join(MENU),
                    help="comma-separated policies to choose from (default: MENU)")
    ap.add_argument("--old", action="store_true", help="the original format (one choice question, short descriptions)")
    ap.add_argument("--prefer", default="", help='--old only, e.g. "prefer throughput"')
    ap.add_argument("--endpoint", default=ENDPOINT, help="--old only")
    ap.add_argument("--model", default="kev-latest", help="--old only")
    args = ap.parse_args()
    policies = [p.strip() for p in args.policies.split(",") if p.strip()]
    known = POLICIES if args.old else WHEN
    unknown = [p for p in policies if p not in known]
    if unknown or not policies:
        ap.error(f"unknown policies {unknown}; choose from {', '.join(known)}")
    if not args.old:
        return run_new(args, policies)

    prev = snapshot()
    sampler = TaskSampler()
    slot = time.monotonic()
    n = 0
    with open(args.log, "a") as log:
        while args.count == 0 or n < args.count:
            # Poll on a fixed clock: a slow step does not push back the next poll,
            # and polls that were missed are skipped rather than made up for.
            slot += args.interval
            skipped = max(0, int((time.monotonic() - slot) // args.interval) + 1)
            slot += skipped * args.interval
            sampler.wait_until(slot)
            start = time.monotonic()
            cur = snapshot()
            state = describe(prev, cur, args.prefer, sampler.counts())
            prev = cur
            rec = {"time": time.strftime("%H:%M:%S"), "mono": round(start, 3), "state": state, "skipped": skipped,
                   "late_ms": round((start - slot) * 1000, 1)}
            try:
                ans = ask_kev(args.endpoint, args.model, state, timeout=10, policies=policies)
                a = ans["answers"]["scheduler"]
                rec.update(choice=a["choice"], confidence=a.get("confidence"),
                           probabilities=a.get("probabilities"),
                           switch_now=ans["answers"]["switch_now"]["noul"],
                           latency_ms=ans.get("latency_ms"))
                was = None if args.dry_run else current_policy()
                rec["was"] = was
                if not args.dry_run and a["choice"] != was and rec["switch_now"] > 0.5:
                    rec["switch"] = scx_kev(f"set {a['choice']}")
            except Exception as e:  # keep going; record the failure
                rec["error"] = str(e)
            n += 1
            rec["took_ms"] = round((time.monotonic() - start) * 1000, 1)
            log.write(json.dumps(rec) + "\n")
            log.flush()
            probs = " ".join(f"{k}={v:.2f}" for k, v in (rec.get("probabilities") or {}).items())
            print(f"{rec['time']} {rec.get('choice', 'ERROR')} "
                  f"({'was ' + str(rec.get('was')) if not args.dry_run else 'dry run'}"
                  f"{', switched' if 'switch' in rec else ''}) [{probs}] switch_now={rec.get('switch_now', 0):.2f} "
                  f"{rec.get('latency_ms', '')}ms | {state}"
                  + (f" | {rec['error']}" if 'error' in rec else ""), flush=True)


def run_new(args, policies):
    """Poll on a fixed clock, describe the state in the tested format, ask one yes/no per
    policy, and switch to the top policy once it has won --confirm polls in a row (Jev gives
    a different top answer to the same state about 1 time in 8)."""
    sampler = make_sampler()
    wakes = WakeStats()     # empty until scx_kev has pinned its wake-up counters
    wakes.read()
    prev = read_system()
    slot = time.monotonic()
    # The first decision comes after --first seconds (rates need two reads), then every --interval.
    slot += min(args.first, args.interval) - args.interval
    streak, n = (None, 0), 0
    with open(args.log, "a") as log:
        while args.count == 0 or n < args.count:
            slot += args.interval
            skipped = max(0, int((time.monotonic() - slot) // args.interval) + 1)
            slot += skipped * args.interval
            sampler.wait_until(slot)
            start = time.monotonic()
            cur = read_system()
            groups = sampler.groups(wakes.read())
            state = state_text(groups, prev, cur, args.goal, args.target or None)
            prev = cur
            rec = {"time": time.strftime("%H:%M:%S"), "mono": round(start, 3), "state": state, "skipped": skipped,
                   "late_ms": round((start - slot) * 1000, 1), "ask": args.ask, "goal": args.goal}
            if args.target and not any(g["name"] == args.target for g in groups):
                # The program whose responses count is not running (or not yet seen twice): a decision now would be
                # about the other load only, and a wrong policy for a few seconds ruins the target's p99 (live3, 5 Dec).
                rec["waiting"] = f"{args.target} not seen yet"
                streak = (None, 0)
                n += 1
                rec["took_ms"] = round((time.monotonic() - start) * 1000, 1)
                log.write(json.dumps(rec) + "\n"); log.flush()
                print(f"{rec['time']} waiting: {rec['waiting']}", flush=True)
                continue
            try:
                if args.ask == "rule":
                    yes, r = {p: float(p == rule(groups)) for p in policies}, {}
                else:
                    yes, r = ask_yesno(args.ask, state, policies)
                best = max(yes, key=yes.get)
                streak = (best, streak[1] + 1 if streak[0] == best else 1)
                rec.update(yes={k: round(v, 3) for k, v in yes.items()}, choice=best, streak=streak[1],
                           sampler=type(sampler).__name__,
                           model=r.get("model"), tokens=r.get("usage"))
                was = None if args.dry_run else current_policy()
                rec["was"] = was
                if not args.dry_run and best != was and streak[1] >= args.confirm:
                    rec["switch"] = scx_kev(f"set {best}")
            except Exception as e:  # keep going; record the failure
                rec["error"] = f"{type(e).__name__}: {e}"
            n += 1
            rec["took_ms"] = round((time.monotonic() - start) * 1000, 1)
            log.write(json.dumps(rec) + "\n")
            log.flush()
            yes_s = " ".join(f"{k}={v:.2f}" for k, v in (rec.get("yes") or {}).items())
            print(f"{rec['time']} {rec.get('choice', 'ERROR')} x{rec.get('streak', 0)} "
                  f"({'was ' + str(rec.get('was')) if not args.dry_run else 'dry run'}"
                  f"{', switched' if 'switch' in rec else ''}) [{yes_s}] {rec['took_ms']}ms | {state}"
                  + (f" | {rec['error']}" if 'error' in rec else ""), flush=True)


if __name__ == "__main__":
    main()
