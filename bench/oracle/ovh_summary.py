#!/usr/bin/env python3
"""Overhead of the combined scheduler: each policy inside scx_kev vs the same upstream scheduler run alone.
Prints the median of the valid runs (not ejected) per workload, ours / upstream.
usage: ovh_summary.py [results/ovh.jsonl]"""
import json, statistics as st, sys
F = sys.argv[1] if len(sys.argv) > 1 else "results/ovh.jsonl"
KEY = {"pp_idle": "rt_mean_us", "hackbench_pipe_g6": "seconds", "schbench_t12": "rps", "sysbench_t24": "events_per_s"}
L = [json.loads(l) for l in open(F) if l.strip()]
ok = lambda r: r.get("metrics") and r.get("ejected_s") is None
for w, k in KEY.items():
    out = []
    for p in ("bpfland", "cosmos"):
        v = {q: [r["metrics"][k] for r in L if ok(r) and r["workload"] == w and r["policy"] == q] for q in (p, p + "_up")}
        if not v[p] or not v[p + "_up"]:
            out.append(f"{p}: {len(v[p])} / {len(v[p + '_up'])} valid runs"); continue
        a, b = st.median(v[p]), st.median(v[p + "_up"])
        out.append(f"{p}: {a:.4g} / {b:.4g} ({100 * (a / b - 1):+.1f}%, {len(v[p])}/{len(v[p + '_up'])} runs)")
    print(f"{w:18s} {k:13s} " + "   ".join(out))
for q in ("bpfland_up", "cosmos_up"):
    R = [r for r in L if r["policy"] == q]
    print(f"{q}: ejected by the kernel in {sum(1 for r in R if r.get('ejected_s') is not None)} of {len(R)} runs")
