#!/usr/bin/env python3
"""rec9: the 20 tuning workloads recorded again after main got dedicated host cores (5 Dec), with host energy.
Compares each test's best policy with rec8 (same workloads and harness, old setup) and reports watts per policy.
usage: rec9_report.py  -> results/rec9_report/report.html (+ data.json)"""
import collections, json, math, os, statistics as st
import energy, report_lib as R

MENU = ["cosmos", "bpfland", "short", "nest", "beerland"]
OUT = "results/rec9_report"
gm = lambda v: math.exp(sum(map(math.log, v)) / len(v))


def load(fn):
    return [json.loads(l) for l in open(fn, "rb").read().split(b"\n") if l.strip(b"\0").strip()]


def goals(w):
    if w.startswith("cyclic"): return [("tail", "p99_us")]
    if w.startswith("schbench"): return [("tail", "req_p99_us"), ("runtime", "rps")]
    if w == "nginx": return [("tail", "p99_us"), ("runtime", "rps")]
    return [("runtime", None)]


def costs(recs):
    """{(goal, workload): {policy: slowdown vs the best menu policy}}, from medians over repeats."""
    out = {}
    for w in sorted({r["workload"] for r in recs}):
        for g, k in goals(w):
            v = {}
            for p in MENU:
                xs = []
                for r in recs:
                    if r["workload"] == w and r["policy"] == p and r.get("metrics") and r.get("ejected_s") is None:
                        m = r["metrics"]; key = k or next(iter(m))
                        if key in m: xs.append((m[key], r["dir"] if k is None else ("low" if key.endswith("_us") else "high")))
                if xs:
                    m = st.median(x for x, _ in xs)
                    v[p] = m if xs[0][1] == "low" else 1 / m
            if len(v) == len(MENU):
                b = min(v.values()); out[g, w] = {p: v[p] / b for p in MENU}
    return out


def main():
    old, new = load("results/rec8.jsonl"), load("results/rec9.jsonl")
    energy.attach(new, "results/rec9_energy.log")
    idle = energy.watts(energy.load("results/rec9_energy.log"), float(open("results/rec9.idle_start").read()) + 5,
                        float(open("results/rec9.idle_end").read()) - 2)
    C8, C9 = costs(old), costs(new)
    keys = [k for k in C9 if k in C8]
    best = lambda c: min(c, key=c.get)
    spread = lambda c: max(c.values())
    rows, same, kept = [], 0, []
    for g, w in sorted(keys):
        b8, b9 = best(C8[g, w]), best(C9[g, w])
        ok = b8 == b9 or C9[g, w][b8] <= 1.10
        same += ok
        kept.append(C9[g, w][b8])
        cells = []
        for p in MENU:
            cls = "best" if p == b9 else ""
            cells.append(f'<span class="{cls}" title="rec8: {C8[g, w][p]:.2f}">{C9[g, w][p]:.2f}</span>')
        rows.append([w, g, b8, f"<strong>{b9}</strong>" if b8 != b9 else b9, f"{C9[g, w][b8]:.2f}",
                     f"{spread(C8[g, w]):.1f} → {spread(C9[g, w]):.1f}"] + cells)

    ej = collections.Counter((r["workload"], r["policy"]) for r in new if r.get("ejected_s") is not None or not r.get("metrics"))
    data = {"C8": {f"{g}|{w}": v for (g, w), v in C8.items()}, "C9": {f"{g}|{w}": v for (g, w), v in C9.items()},
            "idle": idle, "ejected_or_failed": {f"{w}|{p}": n for (w, p), n in ej.items()}}

    # ---- energy -------------------------------------------------------------
    W = collections.defaultdict(lambda: collections.defaultdict(list))
    J = collections.defaultdict(lambda: collections.defaultdict(list))
    for r in new:
        if r.get("pkg_w") and r.get("ejected_s") is None and r.get("metrics"):
            W[r["workload"]][r["policy"]].append(r["pkg_w"])
            J[r["workload"]][r["policy"]].append(r["core_w"])
    wl = sorted(W)
    above = {w: {p: st.mean(W[w][p]) - idle["pkg_w"] for p in MENU if W[w][p]} for w in wl}
    rel = {p: gm([st.mean(W[w][p]) / st.mean([st.mean(W[w][q]) for q in MENU if W[w][q]]) for w in wl if W[w][p]]) for p in MENU}
    rep_noise = [abs(a - b) for w in wl for p in MENU if len(W[w][p]) == 2 for a, b in [W[w][p]]]
    data["watts"] = {w: {p: W[w][p] for p in MENU} for w in wl}
    # fixed-work tests: energy per run = watts x seconds, relative to the policy with the least
    fixed = [w for w in wl if any(r["workload"] == w and r["dir"] == "low" and "seconds" in (r.get("metrics") or {}) for r in new)]
    EJ = {w: {p: st.mean(W[w][p]) * st.median(r["wall"] for r in new if r["workload"] == w and r["policy"] == p and r.get("pkg_w"))
              for p in MENU if W[w][p]} for w in fixed}

    # ---- page ---------------------------------------------------------------
    moved = [r for r in rows if r[2] != r[3].replace("<strong>", "").replace("</strong>", "")]
    body = R.tiles([
        ("tests compared", len(keys), "workload × goal, all 5 policies recorded both times"),
        ("best policy unchanged", f"{same} of {len(keys)}", "same winner, or the old winner within 10% of the new best"),
        ("cost of keeping the old winner", f"{gm(kept):.2f}x", "geometric mean slowdown on the new setup"),
        ("idle package power", f"{idle['pkg_w']:.1f} W", f"core zone {idle['core_w']:.1f} W; whole host CPU package"),
    ])
    body += "<h2>Did the best policy change with dedicated cores?</h2>"
    body += R.setup("20 tuning workloads × 5 policies (cosmos, bpfland, short, nest, beerland) × 2 repeats, 12 s each, kev_trace "
                    "tracer loaded, scx_kev ten4 build, no agent · rec9: 5 Dec 2026, main on 4 dedicated host cores (threads 1-4, "
                    "SMT siblings empty), KVM halt polling 0 · rec8: 4 Dec, same harness, vCPUs unpinned, halt polling 200 µs · "
                    "slowdown = median over repeats vs the best of the 5 policies in that recording")
    body += R.bars("Slowdown of rec8's best policy, measured on the new setup", [w if g == "runtime" else f"{w} (tail)" for g, w in sorted(keys)],
                   [("old winner on new setup", R.AMBER)],
                   {(w if g == "runtime" else f"{w} (tail)"): {"old winner on new setup": C9[g, w][best(C8[g, w])]} for g, w in sorted(keys)},
                   "slowdown vs new best", ymin=0.9, ymax=1.2, ref=1.1, H=480)
    body += ("<p>Policy columns: slowdown on the new setup (hover for rec8's). Bold is the new best. "
             "\"spread\" is how far apart the best and worst policy are.</p>")
    body += R.table(["test", "goal", "rec8 best", "rec9 best", "rec8 best now", "spread"] + MENU, rows)

    body += "<h2>Power per policy</h2>"
    body += R.setup(f"host CPU package energy (RAPL, AMD: package and core zones only, no DRAM or wall power) read every ~1.2 s "
                    f"from the Proxmox host, joined with each run's 12 s window · the package also powers the other guests "
                    f"(model, karen, exposed, 3 containers), so watts are host-wide · idle baseline {idle['pkg_w']:.1f} W, measured "
                    f"for 60 s before the recording · repeat-to-repeat difference: median {st.median(rep_noise):.2f} W, "
                    f"90th percentile {sorted(rep_noise)[int(.9 * len(rep_noise))]:.2f} W")
    body += R.bars("Package watts above idle, per workload and policy", wl, [(p, R.COL[p]) for p in MENU], above,
                   "W above idle", labels=False, H=500, tip=lambda g, n, v: f"{g}, {n}: {v:.1f} W above idle ({v + idle['pkg_w']:.1f} W)")
    dev = {w: {p: st.mean(W[w][p]) - st.mean([st.mean(W[w][q]) for q in MENU if W[w][q]]) for p in MENU if W[w][p]} for w in wl}
    body += ("<p>On busy tests every policy draws about the same power: the 4 cores are full either way. The policies differ "
             "only where the load leaves CPUs idle part of the time (rate-limited schbench, sysbench). The next chart shows each "
             "policy's difference from the test's average, so those differences are visible.</p>")
    body += R.bars("Package watts minus the test's average over the 5 policies", wl, [(p, R.COL[p]) for p in MENU], dev,
                   "W vs test average", labels=False, H=500, ymin=-5, ymax=5,
                   tip=lambda g, n, v: f"{g}, {n}: {v:+.1f} W vs the 5-policy average")
    body += R.bars("Power relative to the 5-policy average, geometric mean over all 20 tests", ["all workloads"],
                   [(p, R.COL[p]) for p in MENU], {"all workloads": rel}, "relative power", ymin=0.95, ymax=1.03, H=300,
                   fmt=lambda v: f"{v:.3f}")
    if EJ:
        body += "<h3>Energy per run on fixed-work tests</h3><p>On tests that do a fixed amount of work, a policy that finishes sooner " \
                "can use more watts but less energy. Joules = package watts × run time (host-wide, idle included).</p>"
        body += R.bars("Package energy per run, fixed-work tests", fixed, [(p, R.COL[p]) for p in MENU], EJ, "joules per run",
                       log=True, ymin=100, labels=False, tip=lambda g, n, v: f"{g}, {n}: {v:.0f} J")
    body += f"<h2>Runs</h2><p>{len(new)} runs; ejected or failed: {dict(ej) or 'none'}.</p>"

    os.makedirs(OUT, exist_ok=True)
    open(f"{OUT}/report.html", "w").write(R.page("rec9: tuning tests on dedicated cores, with power",
                                                 "5 Dec 2026 · main (Proxmox VM 101, 4 dedicated cores of a Ryzen 5 5600X)", body))
    json.dump(data, open(f"{OUT}/data.json", "w"), indent=1)
    print(f"same best {same}/{len(keys)}; keep-old-winner cost {gm(kept):.2f}; idle {idle}; relative power {rel}")
    for r in moved:
        print("moved:", r[0], r[1], r[2], "->", r[3], "old winner now", r[4])


if __name__ == "__main__":
    main()
