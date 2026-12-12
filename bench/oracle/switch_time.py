#!/usr/bin/env python3
"""How long a policy switch takes: reloading the scheduler versus switching inside scx_kev.
  reload:   stop scx_kev (policy A) and start it again with policy B, as a separate-scheduler design must. Measures the
            time sched_ext has no scheduler attached (the kernel runs EEVDF then) and the total until B is attached.
  in-place: `scx_kev set B` over its socket. Measures the reply time and the time until the BPF side has noticed the
            switch on CPU 0 (its nr_switches counter), polled every ~1 ms.
Idle and under load (4 openssl hogs + hackbench), N repeats each, alternating policy pairs.
usage: sudo python3 switch_time.py BIN [N] -> results/switch_time.json"""
import json, os, re, socket, statistics as st, subprocess, sys, time

BIN, N = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 15
SCX = "/sys/kernel/sched_ext"
PAIRS = [("cosmos", "bpfland"), ("bpfland", "short"), ("short", "nest"), ("nest", "cosmos")]
LOAD = "openssl speed -multi 4 -seconds 300 -bytes 16384 -evp sha256 >/dev/null 2>&1 & while :; do hackbench -p -g 4 -l 20000 >/dev/null 2>&1; done"
state = lambda: open(f"{SCX}/state").read().strip()


def wait(pred, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.001)
    raise RuntimeError("timeout")


def start(pol):
    p = subprocess.Popen([BIN, "--mode", pol], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    wait(lambda: state() == "enabled" and os.path.exists("/run/scx_kev.sock"))
    return p


def stop(p):
    p.send_signal(2); p.wait(30)
    wait(lambda: state() == "disabled")


def cmd(line):
    s = socket.socket(socket.AF_UNIX); s.connect("/run/scx_kev.sock"); s.sendall((line + "\n").encode())
    r = s.makefile().readline().strip(); s.close(); return r


switches = lambda: int(re.search(r"switches=(\d+)", cmd("status"))[1])
out = {}
for load in ("idle", "load"):
    lp = subprocess.Popen(LOAD, shell=True, start_new_session=True) if load == "load" else None
    time.sleep(3 if lp else 0)
    rel, inp = [], []
    for i in range(N):
        a, b = PAIRS[i % len(PAIRS)]
        # reload: A attached -> stop -> start with B
        p = start(a); time.sleep(1)
        t0 = time.monotonic(); p.send_signal(2); p.wait(30); wait(lambda: state() == "disabled"); t1 = time.monotonic()
        q = subprocess.Popen([BIN, "--mode", b], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        wait(lambda: state() == "enabled"); t2 = time.monotonic()
        rel.append({"detach_ms": (t1 - t0) * 1e3, "gap_ms": (t2 - t1) * 1e3, "total_ms": (t2 - t0) * 1e3})
        # in-place: B attached -> set A
        wait(lambda: os.path.exists("/run/scx_kev.sock")); time.sleep(1)
        n0 = switches(); t0 = time.monotonic(); r = cmd(f"set {a}"); t1 = time.monotonic()
        wait(lambda: switches() > n0, 5); t2 = time.monotonic()
        inp.append({"reply_ms": (t1 - t0) * 1e3, "noticed_ms": (t2 - t0) * 1e3, "reply": r})
        stop(q)
    if lp:
        os.killpg(lp.pid, 9); subprocess.run(["pkill", "-x", "openssl|hackbench"])
    summ = lambda xs, k: {"median": round(st.median(x[k] for x in xs), 2), "max": round(max(x[k] for x in xs), 2),
                          "min": round(min(x[k] for x in xs), 2)}
    out[load] = {"reload": {k: summ(rel, k) for k in ("detach_ms", "gap_ms", "total_ms")},
                 "in_place": {k: summ(inp, k) for k in ("reply_ms", "noticed_ms")}, "runs": {"reload": rel, "in_place": inp}}
    print(load, json.dumps({k: v for k, v in out[load].items() if k != "runs"}), flush=True)
json.dump(out, open("results/switch_time.json", "w"), indent=1)
