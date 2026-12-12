#!/usr/bin/env python3
"""End-to-end test of the live agent (kev_agent.py, with Jev in the format that tested best offline, and with the simple rule).
Each case runs a workload four ways: scx_kev starting on a policy with the agent (Jev or the rule) free to switch,
the same policy fixed, and the policy that is best for that workload fixed. The workload runs for
--D seconds (fixed-work tests take as long as they take), so the agent's first seconds count too.
usage: KEV_BIN=... SCRIPT=live_test.py ./run.sh --out results/live1.jsonl [--reps 3] [--D 40]"""
import argparse, json, os, random, subprocess, tempfile, time
import oracle as o
import kev_agent as K      # MENU: the agent's menu; "fixed best" is the best policy on it
AGENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../kev_agent/kev_agent.py")
# workload: (goal, program whose responses count, policy to start from, best policy from the recordings)
CASES = {"sysbench_t16":   ("runtime", None, "cosmos", "bpfland"),
         "hackbench_pipe": ("runtime", None, "cosmos", "short"),
         "schbench_t16":   ("tail", "schbench", "bpfland", "short"),
         "cyclic_lu4":     ("tail", "cyclictest", "cosmos", "bpfland"),
         # 11 Dec: three phases with different best policies (oracle.PHASES3); use --modes with "fixed <policy>"
         "phases3":        ("runtime", None, "bpfland", "bpfland")}


def held3_cases():
    """The held3 tests where the menu differs by >10%, as "workload@goal": every case starts on bpfland, the best single
    policy on held3, and "fixed best" is the best policy in the held3 recording (12 s runs)."""
    import rec9_report
    from rec9_report import costs, load
    rec9_report.MENU = rec9_report.MENU + ["pair"]     # costs() scores only MENU
    # pair was recorded on these tests on 10 Dec (results/held3x.jsonl); the other policies come from held3
    C = costs(load("results/held3.jsonl") + [r for r in load("results/held3x.jsonl") if r["policy"] == "pair"])
    return {f"{w}@{g}": (g, ("cyclictest" if w.startswith("cyclic") else "schbench") if g == "tail" else None,
                         "bpfland", min((p for p in c if p in K.MENU), key=c.get)) for (g, w), c in sorted(C.items())
            if max(c.values()) > 1.10}

def pp5_cases():
    """The third pair held-out set (results/pp5.jsonl): runtime goal, every case starts on bpfland, and "fixed best"
    is the policy with the best median round trip in that recording (12 s runs, 6 policies)."""
    import statistics as st
    from rec9_report import load
    L = [r for r in load("results/pp5.jsonl") if r.get("metrics") and r.get("ejected_s") is None]
    out = {}
    for w in sorted({r["workload"] for r in L}):
        med = {p: st.median(r["metrics"]["rt_mean_us"] for r in L if r["workload"] == w and r["policy"] == p)
               for p in {r["policy"] for r in L if r["workload"] == w}}
        out[w] = ("runtime", None, "bpfland", min((p for p in med if p in K.MENU), key=med.get))
    return out

class WithAgent(o.Observer):
    """Records as usual and runs the live agent next to the load, at real-time priority as start.sh does."""
    args, last_log, spawned = None, [], None
    def start(self):
        super().start()
        self.p = None
        if WithAgent.args:
            self.log = tempfile.mktemp(suffix=".jsonl")
            WithAgent.spawned = time.monotonic()
            self.p = subprocess.Popen(["python3", AGENT, *WithAgent.args, "--log", self.log],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                      start_new_session=True)
            subprocess.run(["sudo", "prlimit", "--pid", str(self.p.pid), "--rttime=1000000:2000000"])
            subprocess.run(["sudo", "chrt", "-R", "-r", "-p", "1", str(self.p.pid)])
    def join(self, timeout=None):
        if self.p:
            self.p.terminate(); self.p.wait(10)
            WithAgent.last_log = [json.loads(l) for l in open(self.log)] if os.path.exists(self.log) else []
            if os.path.exists(self.log): os.remove(self.log)
        super().join(timeout)
o.Observer = WithAgent
# The agent switches policies, so "still running" means scx_kev is still attached, whatever its policy.
o.is_running = lambda policy: o.attached()[0] == "enabled" and o.attached()[1].startswith("kev")

DEFAULT_CASES = ",".join(CASES)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True); ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--D", type=int, default=40); ap.add_argument("--limit", type=float, default=150)
    ap.add_argument("--cases", default=DEFAULT_CASES); ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--start", type=int, default=1, help="resume: skip the runs before this number (same seed, same order)")
    ap.add_argument("--modes", default="agent jev,agent rule,fixed start,fixed best",
                    help='also "fixed <policy>" to hold any policy')
    ap.add_argument("--skip-known", action="store_true",
                    help="drop fixed <policy> cells whose policy is the case's start or best (already recorded)")
    ap.add_argument("--held3", action="store_true", help="the held3 cases (held3_cases) instead of CASES")
    ap.add_argument("--pp5", action="store_true", help="the third pair held-out set (pp5_cases) instead of CASES")
    a = ap.parse_args()
    if a.pp5:
        CASES.clear(); CASES.update(pp5_cases())
        if a.cases == DEFAULT_CASES:
            a.cases = ",".join(CASES)
    if a.held3:
        CASES.clear(); CASES.update(held3_cases())
        if a.cases == DEFAULT_CASES:
            a.cases = ",".join(CASES)
    # the agent reads its counters from the kev_tasks BPF iterator when it is pinned
    subprocess.run([os.path.join(os.path.dirname(AGENT), "bpf", "pin.sh")], check=True)
    cells = [(w, mode) for w in a.cases.split(",") for mode in a.modes.split(",")
             if not (a.skip_known and mode.split()[1] in CASES[w][2:])
             and not (mode == "fixed best" and CASES[w][3] == CASES[w][2])] * a.reps   # best == start: one run serves
    random.Random(a.seed).shuffle(cells)
    err = open(a.out + ".sched.log", "a")
    try:
        for i, (w, mode) in enumerate(cells):
            if i + 1 < a.start:
                continue
            goal, target, start, best = CASES[w]
            pol = {"fixed best": best, "fixed start": start}.get(mode, start)
            if mode.startswith("fixed ") and mode not in ("fixed best", "fixed start"):
                pol = mode.split()[1]
            WithAgent.args = (["--ask", mode.split()[1], "--goal", goal, "--interval", "3", "--confirm", "2"]
                              + (["--target", target] if target else [])) if mode.startswith("agent") else None
            WithAgent.last_log = []
            try:
                rec = o.run_one(w.split("@")[0], pol, a.D, a.limit, err, False)
            except Exception as e:
                rec = {"workload": w, "policy": pol, "error": f"harness: {e}", "metrics": None}
            rec.update(case=w, mode=mode, goal=goal, start=start, best=best, agent=WithAgent.last_log,
                       agent_spawned=WithAgent.spawned if mode.startswith("agent") else None)
            with open(a.out, "a") as f: f.write(json.dumps(rec) + "\n")
            sw = [(x["time"], x.get("was"), x.get("choice")) for x in WithAgent.last_log if "switch" in x]
            errs = sum("error" in x for x in WithAgent.last_log)
            print(f"{i+1}/{len(cells)} {w} {mode} ({pol}) {rec.get('metrics') or rec.get('error')} "
                  f"{'EJECTED ' if rec.get('ejected_s') is not None else ''}switches {sw} agent errors {errs}", flush=True)
    finally:
        o.detach()

if __name__ == "__main__":
    main()
