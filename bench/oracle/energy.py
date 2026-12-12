"""Join a recording with a host energy log (recorded on the VM host; the logger is not included): average CPU-package and core watts over each
run's foreground window [t_start, t_end]. Since 5 Dec main's 4 vCPUs have dedicated host cores, but the package
also powers the other guests, so watts are host-wide; compare policies on the same workload, not absolute values."""
import bisect

WRAP = 65532610987


def load(fn):
    rows = []
    for line in open(fn):
        f = line.split()
        if len(f) == 3:
            rows.append((float(f[0]), int(f[1]), int(f[2])))
    # unwrap the counters into monotonic microjoules
    out, add, prev = [], [0, 0], None
    for t, p, c in rows:
        if prev:
            if p < prev[1]: add[0] += WRAP
            if c < prev[2]: add[1] += WRAP
        prev = (t, p, c)
        out.append((t, p + add[0], c + add[1]))
    return out


def at(log, ts, t):
    """Interpolated (package, core) microjoules at epoch t, or None outside the log or across a gap > 5 s."""
    i = bisect.bisect_left(ts, t)
    if i == 0 or i == len(ts):
        return None
    (ta, pa, ca), (tb, pb, cb) = log[i - 1], log[i]
    if tb - ta > 5:
        return None
    w = (t - ta) / (tb - ta)
    return pa + w * (pb - pa), ca + w * (cb - ca)


def watts(log, t0, t1):
    ts = [r[0] for r in log]
    a, b = at(log, ts, t0), at(log, ts, t1)
    if not a or not b or t1 <= t0:
        return None
    return {"pkg_w": (b[0] - a[0]) / 1e6 / (t1 - t0), "core_w": (b[1] - a[1]) / 1e6 / (t1 - t0)}


def attach(records, fn):
    """Add pkg_w / core_w to every record that has t_start / t_end inside the log."""
    log = load(fn)
    for r in records:
        if r.get("t_start") and r.get("t_end"):
            w = watts(log, r["t_start"], r["t_end"])
            if w:
                r.update(w)
    return records
