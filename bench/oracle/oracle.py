#!/usr/bin/env python3
"""Which scheduler is best for which workload, and what would Kev have picked?

Runs every (workload, policy) cell several times in random order, each run on a
freshly attached scheduler, and appends one JSON line per run:
  - the workload's metrics (see WORKLOADS: the first one is the primary metric)
  - whether the scheduler stayed attached for the whole run ("ejected")
  - what the agent would have seen every few seconds ("obs": raw numbers + text),
    and, for each, Kev's answer to the same question start.sh's agent asks

    ./oracle.py --reps 3 --out results/pilot.jsonl [--workloads a,b] [--policies x,y]

Needs passwordless sudo. Run it under `chrt -R -r 1` (see run.sh) so that the
harness is not starved by the load; the load itself is started as normal tasks.
"""
import argparse, json, os, random, re, signal, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "kev_agent"))
import kev_agent  # noqa: E402
import kev_trace  # noqa: E402

PTS = os.path.expanduser("~/.phoronix-test-suite/installed-tests/pts")
NPB = os.path.join(ROOT, "bench/src/npb-omp/bin")
SCHBENCH = f"{PTS}/schbench-1.2.0/schbench-20230421/schbench"
SYSBENCH = f"{PTS}/sysbench-1.1.0/sysbench-1.0.20/src/sysbench"
SEVENZ_C = f"{PTS}/compress-7zip-1.13.1/C"
KEV = os.environ.get("KEV_BIN") or os.path.join(ROOT, "scx/target/release-fast/scx_kev")
SCX = "/sys/kernel/sched_ext"

# Held out: prompts, cutoffs and features are never chosen using these.
TEST = ["lu_5x5", "ft_6x15", "forks", "pipes", "sysbench_t32", "hackbench_socket_g4",
        "cyclic_zstd", "schbench_zstd",
        "redis", "sqlite", "flac_2"]      # light load; held out before any of them was run
# Second held-out set, tail goal only (5 Dec, recorded with the kev_trace tracer): chosen before any was run, to
# check description changes that the first set cannot judge (it has no tail test where nest is best).
TEST2 = ["cyclic_hackbench_sock", "cyclic_hackbench_g8", "cyclic_hackbench_t", "cyclic_pipes", "cyclic_sysbench",
         "cyclic_ft", "cyclic_mixed", "schbench_hackbench", "schbench_sysbench", "schbench_t24"]
TEST = TEST + TEST2
# Third held-out set (5 Dec, dedicated host cores, with host energy): both goals, chosen before any was run, to
# confirm the shared descriptions chosen in exp11 once. Nothing is tuned on it.
TEST3 = ["hackbench_pipe_g6", "hackbench_tsock", "sysbench_t24", "mg_6x30", "is_8x50", "zstd_t4", "lu_3x3",
         "schbench_t12", "schbench_lu", "schbench_pipes", "cyclic_cg", "cyclic_hackbench_g2", "cyclic_hogs4",
         "cyclic_sysbench_t8"]
TEST = TEST + TEST3

POLICIES = {   # name -> (command, expected ops prefix)
    "eevdf":   (None, None),
    "cosmos":  ([KEV, "--mode", "cosmos"], "kev"),
    "bpfland": ([KEV, "--mode", "bpfland"], "kev"),
    "fifo":    ([KEV, "--mode", "fifo"], "kev"),
    "local":   ([KEV, "--mode", "local"], "kev"),
    "short":   ([KEV, "--mode", "short"], "kev"),
    "flash":   ([KEV, "--mode", "flash"], "kev"),      # needs a scx_kev built with --features flash
    "beerland": ([KEV, "--mode", "beerland"], "kev"),
    "nest":     ([KEV, "--mode", "nest"], "kev"),
    "fair":     ([KEV, "--mode", "fair"], "kev"),
    "sjf":      ([KEV, "--mode", "sjf"], "kev"),
    "pair":     ([KEV, "--mode", "pair"], "kev"),     # needs a scx_kev with pair (kev-build/pair2 or later)
    "lavd":    (["/usr/local/bin/scx_lavd"], "lavd"),
    # 11 Dec, overhead test: the upstream schedulers on their own (same scx tree as scx_kev), default options
    "bpfland_up": ([os.path.join(ROOT, "scx/target/release-fast/scx_bpfland")], "bpfland"),
    "cosmos_up":  ([os.path.join(ROOT, "scx/target/release-fast/scx_cosmos")], "cosmos"),
}

# ---- workloads -----------------------------------------------------------
# fg: foreground command whose output gives the primary metric.
# bg: background load, started 2 s earlier and killed when fg ends.
# D is the run length in seconds for time-based commands.
HOGS = "openssl speed -multi {n} -seconds 300 -bytes 16384 -evp sha256"
BUILD = ("cd %s && for i in 1 2 3 4 5 6 7 8 9; do ls *.c; done | "
         "xargs -P{n} -I@ gcc -O2 -c -o /dev/null @ 2>/dev/null" % SEVENZ_C)
CYC = "sudo cyclictest --policy other -q -t 2 -i 2000 -D {D} -h 60000"
SCHB = SCHBENCH + " -m 1 -t {t} -r {D} -i 1000 -w 2"

def npb(o):
    return {"seconds": float(re.search(r"Time in seconds =\s*([\d.]+)", o)[1])}

def hackb(o):
    return {"seconds": float(re.search(r"^Time: ([\d.]+)", o, re.M)[1])}

def sysb(o):
    return {"events_per_s": float(re.search(r"events:\s+(\d+)", o)[1])
            / float(re.search(r"total time:\s+([\d.]+)s", o)[1])}

def schb(o):
    out = {}
    for kind, key in (("Wakeup", "wake"), ("Request", "req")):
        # the last block of each kind is the whole-run summary
        blk = o.rsplit(f"{kind} Latencies percentiles", 1)[1]
        for p, name in (("50.0th", "p50"), ("99.0th", "p99"), ("99.9th", "p999")):
            out[f"{key}_{name}_us"] = float(re.search(re.escape(p) + r":\s*(\d+)", blk)[1])
    out["rps"] = float(re.search(r"average rps: ([\d.]+)", o)[1])
    # p99 request latency is the primary metric (chosen before the pilot)
    return {"req_p99_us": out.pop("req_p99_us"), **out}

def cyc(o):
    """Percentiles over the merged per-thread histograms."""
    hist, over = {}, 0
    for line in o.splitlines():
        f = line.split()
        if re.match(r"^\d{6}$", f[0]) if f else False:
            hist[int(f[0])] = sum(map(int, f[1:]))
        if line.startswith("# Histogram Overflows:"):
            over = sum(map(int, line.split(":")[1].split()))
    n = sum(hist.values()) + over
    def pct(q):
        left = q * n
        for us in sorted(hist):
            left -= hist[us]
            if left <= 0:
                return float(us)
        return 60000.0
    return {"p99_us": pct(.99), "p50_us": pct(.5), "p999_us": pct(.999), "samples": n}

PP = os.path.join(ROOT, "bench/pingpong") + " {D}"
PPX = os.path.join(ROOT, "bench/pingpong") + " {o} {{D}}"

def pp(o):
    f = re.search(r"^roundtrips .*", o, re.M)[0].split()
    d = {k: float(v) for k, v in zip(f[::2], f[1::2])}
    return {"rt_mean_us": d.pop("rt_mean_us"), **d}     # first metric: mean round trip

# 11 Dec: a workload that changes twice (live test of switching more than once). Three 20 s phases, each with a
# different best policy in earlier recordings: ping-pong with 16 B messages next to 4 hogs (pair; bpfland 474x),
# sysbench with 24 threads (bpfland), schbench with 12 workers (nest or pair by throughput).
PHASES3 = ("echo PHASE1; " + HOGS.format(n=4) + " >/dev/null 2>&1 & H=$!; sleep 2; "
           + os.path.join(ROOT, "bench/pingpong") + " -s 16 20; kill $H; pkill -x openssl; sleep 1; "
           "echo PHASE2; " + SYSBENCH + " --threads=24 --time=20 threads run; "
           "echo PHASE3; " + SCHBENCH + " -m 1 -t 12 -r 20 -i 1000 -w 2")

def phases(o):
    a, b, c = o.split("PHASE1", 1)[1].split("PHASE2", 1)[0], o.split("PHASE2", 1)[1].split("PHASE3", 1)[0], o.split("PHASE3", 1)[1]
    return {"p1_rt_mean_us": pp(a)["rt_mean_us"], "p2_events_per_s": sysb(b)["events_per_s"], "p3_rps": schb(c)["rps"],
            "p3_req_p99_us": schb(c)["req_p99_us"]}

def timed(o):
    return {"seconds": float(re.search(r"^real_s ([\d.]+)", o, re.M)[1])}

def mbs(o):
    return {"mb_per_s": float(re.findall(r"([\d.]+) MB/s", o)[-2])}

def clock(cmd):
    """Run cmd and print how long it took."""
    return f's=$(date +%s.%N); {cmd}; echo real_s $(echo "$(date +%s.%N)-$s"|bc)'

ZDATA = os.path.join(ROOT, "bench/src/zdata.bin")
ZSTD = "zstd -b3 -i{D} -T8 " + ZDATA
FORKS = clock("for j in 1 2 3 4; do (for n in $(seq 25000); do /bin/true; done) & done; wait")
PIPES = clock("for j in 1 2 3 4; do (head -c 8000000000 /dev/zero | tr '\\0' a | cat | wc -c) & done; wait")

def nsum(o):     # NPB runs in a loop: total seconds
    return {"seconds": sum(map(float, re.findall(r"Time in seconds =\s*([\d.]+)", o)))}

def lu(n, c): return (f"OMP_NUM_THREADS={n} {NPB}/lu.{c}.x", None, npb, "low")
def omp(b, n, c): return (f"OMP_NUM_THREADS={n} {NPB}/{b}.{c}.x", None, npb, "low")

WORKLOADS = {   # name -> (fg, bg, parser, direction of first metric)
    "hackbench_pipe":   ("hackbench -p -g 10 -l 40000", None, hackb, "low"),
    "hackbench_socket": ("hackbench -g 10 -l 15000", None, hackb, "low"),
    "lu_4":             lu(4, "A"),
    "lu_6":             lu(6, "S"),
    "sp_6":             omp("sp", 6, "A"),
    "lu_6x5":           (f"for i in 1 2 3 4 5; do OMP_NUM_THREADS=6 {NPB}/lu.S.x; done", None,
                         lambda o: {"seconds": sum(map(float, re.findall(r"Time in seconds =\s*([\d.]+)", o)))}, "low"),
    "cg_6":             omp("cg", 6, "B"),
    "sysbench_threads": (SYSBENCH + " --threads=8 --time={D} threads run", None, sysb, "high"),
    # added for the second recording
    "hackbench_g2":     ("hackbench -p -g 2 -l 100000", None, hackb, "low"),
    "hackbench_threads":("hackbench -T -p -g 5 -l 60000", None, hackb, "low"),
    "sysbench_t16":     (SYSBENCH + " --threads=16 --time={D} threads run", None, sysb, "high"),
    "mutex":            (SYSBENCH + " --threads=16 --mutex-num=4 --mutex-locks=4000000 "
                         "--mutex-loops=2000 mutex run", None, sysb, "high"),
    "cyclic_lu4":       (CYC, f"while :; do OMP_NUM_THREADS=4 {NPB}/lu.A.x; done", cyc, "low"),
    "cyclic_sp6":       (CYC, f"while :; do OMP_NUM_THREADS=6 {NPB}/sp.A.x; done", cyc, "low"),
    "schbench_t16":     (SCHB.replace("{t}", "16"), None, schb, "low"),
    "zstd":             (ZSTD, None, mbs, "high"),
    # final test: never used to tune anything (chosen before any of them was run)
    "lu_5x5":           (f"for i in 1 2 3 4 5; do OMP_NUM_THREADS=5 {NPB}/lu.S.x; done", None,
                         lambda o: {"seconds": sum(map(float, re.findall(r"Time in seconds =\s*([\d.]+)", o)))}, "low"),
    "ft_6x15":          (f"for i in $(seq 15); do OMP_NUM_THREADS=6 {NPB}/ft.A.x; done", None,
                         lambda o: {"seconds": sum(map(float, re.findall(r"Time in seconds =\s*([\d.]+)", o)))}, "low"),
    "forks":            (FORKS, None, timed, "low"),
    "pipes":            (PIPES, None, timed, "low"),
    "sysbench_t32":     (SYSBENCH + " --threads=32 --time={D} threads run", None, sysb, "high"),
    "hackbench_socket_g4": ("hackbench -g 4 -l 40000", None, hackb, "low"),
    "cyclic_zstd":      (CYC, f"while :; do zstd -b3 -i5 -T8 {ZDATA}; done", cyc, "low"),
    "schbench_zstd":    (SCHB.replace("{t}", "2"), f"while :; do zstd -b3 -i5 -T8 {ZDATA}; done", schb, "low"),
    "fibo":             (os.path.join(ROOT, "bench/fibo") + " 16 45", None,
                         lambda o: {"seconds": float(re.search(r"time=([\d.]+)", o)[1])}, "low"),
    "build":            ("s=$(date +%s.%N); (" + BUILD.format(n=8).replace(
                         "1 2 3 4 5 6 7 8 9", "1 2 3 4 5 6") + "); "
                         'echo real_s $(echo "$(date +%s.%N)-$s"|bc)', None, timed, "low"),
    "schbench":         (SCHB.replace("{t}", "8"), None, schb, "low"),
    "schbench_hogs":    (SCHB.replace("{t}", "2"), HOGS.format(n=8), schb, "low"),
    "schbench_build":   (SCHB.replace("{t}", "2"), BUILD.format(n=8), schb, "low"),
    "cyclic_hogs":      (CYC, HOGS.format(n=8), cyc, "low"),
    "cyclic_build":     (CYC, BUILD.format(n=8), cyc, "low"),
    "cyclic_hackbench": (CYC, "hackbench -p -g 4 -l 10000000", cyc, "low"),
    # second held-out set (TEST2)
    "cyclic_hackbench_sock": (CYC, "hackbench -g 4 -l 10000000", cyc, "low"),
    "cyclic_hackbench_g8":   (CYC, "hackbench -p -g 8 -l 10000000", cyc, "low"),
    "cyclic_hackbench_t":    (CYC, "hackbench -T -p -g 4 -l 10000000", cyc, "low"),
    "cyclic_pipes":          (CYC, "for j in 1 2; do (while :; do head -c 8000000000 /dev/zero | tr '\\0' a | cat | wc -c; "
                                   "done) & done; wait", cyc, "low"),
    "cyclic_sysbench":       (CYC, SYSBENCH + " --threads=16 --time=300 threads run", cyc, "low"),
    "cyclic_ft":             (CYC, f"while :; do OMP_NUM_THREADS=6 {NPB}/ft.A.x; done", cyc, "low"),
    "cyclic_mixed":          (CYC, "hackbench -p -g 2 -l 10000000 & " + HOGS.format(n=2) + "; wait", cyc, "low"),
    "schbench_hackbench":    (SCHB.replace("{t}", "2"), "hackbench -p -g 4 -l 10000000", schb, "low"),
    "schbench_sysbench":     (SCHB.replace("{t}", "2"), SYSBENCH + " --threads=16 --time=300 threads run", schb, "low"),
    "schbench_t24":          (SCHB.replace("{t}", "24"), None, schb, "low"),
    # third held-out set (TEST3)
    "hackbench_pipe_g6":     ("hackbench -p -g 6 -l 40000", None, hackb, "low"),
    "hackbench_tsock":       ("hackbench -T -g 6 -l 20000", None, hackb, "low"),
    "sysbench_t24":          (SYSBENCH + " --threads=24 --time={D} threads run", None, sysb, "high"),
    "mg_6x30":               (f"for i in $(seq 30); do OMP_NUM_THREADS=6 {NPB}/mg.A.x; done", None, nsum, "low"),
    "is_8x50":               (f"for i in $(seq 50); do OMP_NUM_THREADS=8 {NPB}/is.A.x; done", None, nsum, "low"),
    "zstd_t4":               ("zstd -b3 -i{D} -T4 " + ZDATA, None, mbs, "high"),
    "lu_3x3":                (f"for i in 1 2 3; do OMP_NUM_THREADS=3 {NPB}/lu.A.x; done", None, nsum, "low"),
    "schbench_t12":          (SCHB.replace("{t}", "12"), None, schb, "low"),
    "schbench_lu":           (SCHB.replace("{t}", "2"), f"while :; do OMP_NUM_THREADS=4 {NPB}/lu.A.x; done", schb, "low"),
    "schbench_pipes":        (SCHB.replace("{t}", "2"), "for j in 1 2; do (while :; do head -c 8000000000 /dev/zero | "
                                                       "tr '\\0' a | cat | wc -c; done) & done; wait", schb, "low"),
    "cyclic_cg":             (CYC, f"while :; do OMP_NUM_THREADS=6 {NPB}/cg.A.x; done", cyc, "low"),
    "cyclic_hackbench_g2":   (CYC, "hackbench -p -g 2 -l 10000000", cyc, "low"),
    "cyclic_hogs4":          (CYC, HOGS.format(n=4), cyc, "low"),
    "cyclic_sysbench_t8":    (CYC, SYSBENCH + " --threads=8 --time=300 threads run", cyc, "low"),
    # handoff-pairing stage 0: two threads ping-pong one byte; same/split pin them to one CPU / two CPUs
    "pp_idle":         (PP, None, pp, "low"),
    "pp_hogs4":        (PP, HOGS.format(n=4), pp, "low"),
    "pp_same_idle":    (PP + " 1 1", None, pp, "low"),
    "pp_same_hogs4":   (PP + " 1 1", HOGS.format(n=4), pp, "low"),
    "pp_split_idle":   (PP + " 1 2", None, pp, "low"),
    "pp_split_hogs4":  (PP + " 1 2", HOGS.format(n=4), pp, "low"),
    # stage 2 look-alikes: each side computes 200 us per message (pairing them on one CPU should lose up to 2x);
    # three threads in a ring (no two wake each other both ways, so pair should act like local)
    "pp_work_idle":    (PPX.format(o="-w 200"), None, pp, "low"),
    "pp_work_hogs4":   (PPX.format(o="-w 200"), HOGS.format(n=4), pp, "low"),
    "pp_ring3_idle":   (PPX.format(o="-r 3"), None, pp, "low"),
    "pp_ring3_hogs4":  (PPX.format(o="-r 3"), HOGS.format(n=4), pp, "low"),
}
# Handoff pairing stage 3 held-out set (8 Dec), chosen with pair's description before any of it was run.
# Should pick pair: 64 B and 4 KB messages, a two-process socket echo, 5 us of work per message.
# Should not: 50 us and 1 ms of work per message, a 4-thread ring (plus sysbench_t24, hackbench_pipe_g6).
PP3 = {"pp_s64": PPX.format(o="-s 64"), "pp_s4k": PPX.format(o="-s 4096"),
       "sock": os.path.join(ROOT, "bench/sockecho") + " {D}", "pp_w5": PPX.format(o="-w 5"),
       "pp_w50": PPX.format(o="-w 50"), "pp_w1000": PPX.format(o="-w 1000"), "pp_ring4": PPX.format(o="-r 4")}
WORKLOADS.update({f"{k}_{ld}": (cmd, bg, pp, "low") for k, cmd in PP3.items()
                  for ld, bg in (("idle", None), ("hogs4", HOGS.format(n=4)))})
# Second held-out set for pair (8 Dec), chosen after the fixes (wake line from 50 wake-ups, bpfland description) and
# before any of it was run; nothing is tuned on it. Should pick pair: rpc_* (new program, futex wake-ups), pp_s256_hogs2,
# sock_s1k_hogs2. Should not: pp_w200_hogs2, pp_ring3_hogs2, plus lu_3x3 and zstd_t4 from held3.
RPC = os.path.join(ROOT, "bench/rpc") + " {D}"
WORKLOADS.update({
    "rpc_idle":       (RPC, None, pp, "low"),
    "rpc_hogs4":      (RPC, HOGS.format(n=4), pp, "low"),
    "pp_s256_hogs2":  (PPX.format(o="-s 256"), HOGS.format(n=2), pp, "low"),
    "sock_s1k_hogs2": (os.path.join(ROOT, "bench/sockecho") + " -s 1024 {D}", HOGS.format(n=2), pp, "low"),
    "pp_w200_hogs2":  (PPX.format(o="-w 200"), HOGS.format(n=2), pp, "low"),
    "pp_ring3_hogs2": (PPX.format(o="-r 3"), HOGS.format(n=2), pp, "low"),
})
# Third held-out set for pair (9 Dec), chosen after the "keeps working" rewording and before any of it was run; also
# the live test's cases. Should pick pair: rpc with 8 us of work next to 3 hogs, socket echo with 128 B idle, ping-pong
# with 16 B next to 4 hogs. Should not: ping-pong with 100 us of work idle and 400 us next to 3 hogs, a 5-thread ring
# next to 3 hogs.
WORKLOADS.update({
    "rpc_w8_hogs3":   (os.path.join(ROOT, "bench/rpc") + " -w 8 {D}", HOGS.format(n=3), pp, "low"),
    "sock_s128_idle": (os.path.join(ROOT, "bench/sockecho") + " -s 128 {D}", None, pp, "low"),
    "pp_s16_hogs4":   (PPX.format(o="-s 16"), HOGS.format(n=4), pp, "low"),
    "phases3":        (PHASES3, None, phases, "low"),
    "pp_w100_idle":   (PPX.format(o="-w 100"), None, pp, "low"),
    "pp_w400_hogs3":  (PPX.format(o="-w 400"), HOGS.format(n=3), pp, "low"),
    "pp_ring5_hogs3": (PPX.format(o="-r 5"), HOGS.format(n=3), pp, "low"),
})

# ---- light load: most CPUs idle. The underload meter (under.bt) runs with these. --
PT = os.path.dirname(PTS) + "/pts"
NGINX = ("/usr/sbin/nginx -p /dev/shm -c " + HERE + "/nginx.conf & sleep 1; "
         "wrk -t1 -c8 -d{D}s --latency http://127.0.0.1:8088/; kill $!; wait")
REDIS = ("redis-server --port 6390 --save '' --appendonly no >/dev/null & sleep 1; "
         "redis-benchmark -p 6390 -c 8 -n 600000 -t get --csv; kill $!; wait")
CONFIGURE = ("rm -rf /dev/shm/cfg; mkdir /dev/shm/cfg; cd /dev/shm/cfg; "
             "tar xzf " + PT + "/encode-mp3-1.7.4/lame-3.100.tar.gz; cd lame-3.100; "
             + clock("for i in 1 2 3 4; do ./configure >/dev/null 2>&1; done") + "; rm -rf /dev/shm/cfg")
LAME = PT + "/encode-mp3-1.7.4/lame_/bin/lame -h " + PT + "/timed-audio-encode-1.0.1/pts-trondheim.wav /dev/null"
FLAC = (PT + "/encode-flac-1.9.0/flac_/bin/flac --best --threads=2 -s -f -o /dev/null "
        + PT + "/encode-flac-1.9.0/large-wav-audio-file-speech-sample.wav")
SQLITE = ("rm -rf /dev/shm/sq; mkdir /dev/shm/sq; cd /dev/shm/sq; B=" + PT + "/sqlite-2.3.0; "
          "S=$B/sqlite_/bin/sqlite3; $S x.db \"CREATE TABLE pts1 ('I' SMALLINT NOT NULL, 'DT' TIMESTAMP NOT NULL "
          "DEFAULT CURRENT_TIMESTAMP, 'F1' VARCHAR(4) NOT NULL, 'F2' VARCHAR(16) NOT NULL); PRAGMA journal_mode='wal';\"; "
          + clock("for i in 1 2 3 4 5 6 7 8; do cat $B/sqlite-2500-insertions.txt | $S x.db; done") + "; rm -rf /dev/shm/sq")

def us(x):
    v, u = re.match(r"([\d.]+)(us|ms|s)", x).groups()
    return float(v) * {"us": 1, "ms": 1e3, "s": 1e6}[u]

def wrk(o):
    return {"p99_us": us(re.search(r"^ +99%\s+(\S+)", o, re.M)[1]), "p50_us": us(re.search(r"^ +50%\s+(\S+)", o, re.M)[1]),
            "rps": float(re.search(r"Requests/sec:\s+([\d.]+)", o)[1])}

def redisb(o):
    f = [x.strip('"') for x in re.search(r'^"GET.*$', o, re.M)[0].split(",")]
    return {"p99_us": float(f[6]) * 1e3, "p50_us": float(f[4]) * 1e3, "rps": float(f[1])}

SCHR = SCHBENCH + " -m 1 -t {t} -r {D} -i 1000 -w 2 -R {r}"
LIGHT = {
    "schbench_r25": (SCHR.replace("{t}", "8").replace("{r}", "250"), None, schb, "low"),
    "schbench_r50": (SCHR.replace("{t}", "8").replace("{r}", "500"), None, schb, "low"),
    "nginx":        (NGINX, None, wrk, "low"),
    "configure":    (CONFIGURE, None, timed, "low"),
    "lame":         (clock(LAME), None, timed, "low"),
    "build_2":      (clock("(" + BUILD.format(n=2).replace("1 2 3 4 5 6 7 8 9", "1 2") + ")"), None, timed, "low"),
    "redis":        (REDIS, None, redisb, "low"),
    "sqlite":       (SQLITE, None, timed, "low"),
    "flac_2":       (clock("for i in 1 2; do " + FLAC + "; done"), None, timed, "low"),
}
WORKLOADS.update(LIGHT)

# ---- energy set (en1, 10 Dec): fixed request rates, so every policy does the same work and watts are energy
# per request. schbench with 8 threads peaks near 890 requests/s on main; the rates span ~11-73% of that.
# Not in LIGHT, so the underload meter (a bpftrace script that would add its own power) stays off.
ENERGY = {f"en_t{t}_r{r}": (SCHR.replace("{t}", str(t)).replace("{r}", str(r)), None, schb, "low")
          for t, r in ((8, 100), (8, 200), (8, 350), (8, 500), (8, 650), (16, 350))}
WORKLOADS.update(ENERGY)

class Underload:
    """Run under.bt; its result says how many CPUs the work was spread over."""
    def __init__(self):
        subprocess.run(["sudo", "pkill", "-INT", "-x", "bpftrace"])
        self.p = subprocess.Popen(["sudo", "bpftrace", os.path.join(HERE, "under.bt")], stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, start_new_session=True)
        self.out = ""
        for line in self.p.stdout:
            self.out += line
            if "READY" in line:
                break
        else:
            raise RuntimeError("bpftrace: " + self.out[-300:])
        time.sleep(0.5)
        self.cpu0 = raw_signals()["cpu"]
    def result(self):
        subprocess.run(["sudo", "pkill", "-INT", "-x", "bpftrace"])
        self.out += self.p.communicate(timeout=20)[0]
        n, used, under = map(int, re.search(r"RESULT n (\d+) used (\d+) under (\d+)", self.out).groups())
        d = [b - a for a, b in zip(self.cpu0, raw_signals()["cpu"])]
        wake = re.search(r"@wake: (\d+)", self.out)
        return {"underload": under / n, "cpus_used": used / n, "idle_exits_per_s": int(wake[1]) / (n * .004) if wake else None,
                "busy": 1 - (d[3] + d[4]) / sum(d), "intervals": n}

# ---- scheduler control ---------------------------------------------------
def read(p):
    try:
        with open(p) as f:
            return f.read().strip()
    except OSError:
        return ""

def attached():
    return read(f"{SCX}/state"), read(f"{SCX}/root/ops")

def wait(pred, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()

def detach():
    for name in ("scx_kev", "scx_lavd", "scx_bpfland", "scx_cosmos"):
        subprocess.run(["sudo", "pkill", "-INT", "-x", name])
    if not wait(lambda: attached()[0] == "disabled"
                and subprocess.run(["pgrep", "-x", "scx_kev|scx_lavd|scx_bpfland|scx_cosmos"],
                                   stdout=subprocess.DEVNULL).returncode, 15):
        raise RuntimeError(f"could not detach: {attached()}")

def attach(policy, errlog):
    detach()
    cmd, prefix = POLICIES[policy]
    if cmd:
        subprocess.Popen(["sudo"] + cmd, stdin=subprocess.DEVNULL, stdout=errlog,
                         stderr=errlog, start_new_session=True)
        if not wait(lambda: attached()[0] == "enabled" and attached()[1].startswith(prefix), 30):
            raise RuntimeError(f"{policy} did not attach: {attached()}")
        if cmd[0] == KEV and kev_agent.current_policy() != policy:
            raise RuntimeError("scx_kev runs the wrong policy")

def is_running(policy):
    state, ops = attached()
    _, prefix = POLICIES[policy]
    return state == "disabled" if prefix is None else (state == "enabled" and ops.startswith(prefix))

# ---- what the agent sees -------------------------------------------------
def raw_signals():
    s = {"t": time.monotonic()}
    for line in open("/proc/stat"):
        f = line.split()
        if f[0] == "cpu":
            s["cpu"] = list(map(int, f[1:9]))
        elif f[0] in ("ctxt", "processes", "procs_running", "procs_blocked"):
            s[f[0]] = int(f[1])
    for r in ("cpu", "io", "memory"):
        s["psi_" + r] = int(read(f"/proc/pressure/{r}").split("total=")[1].split()[0])
    delay = slices = 0
    for line in open("/proc/schedstat"):
        if line.startswith("cpu"):
            f = line.split()
            delay += int(f[8]); slices += int(f[9])
    s["rq_delay_ns"], s["rq_slices"] = delay, slices
    s["softirq"] = sum(map(int, read("/proc/softirqs").split("NET_RX:")[1].split("\n")[0].split()))
    s["resched_ipi"] = sum(int(x) for l in read("/proc/interrupts").splitlines() if l.strip().startswith("RES:")
                           for x in l.split()[1:5])
    vm = dict(l.split() for l in read("/proc/vmstat").splitlines())
    s["pgfault"], s["pgmajfault"] = int(vm["pgfault"]), int(vm["pgmajfault"])
    return s

class Observer(threading.Thread):
    """The agent's loop in dry-run form: sample, describe, ask, record."""
    def __init__(self, interval=3.0, ask=True):
        super().__init__(daemon=True)
        self.interval, self.ask, self.obs, self.stop = interval, ask, [], False
    def run(self):
        sampler = kev_agent.TaskSampler()
        wakes = kev_agent.WakeStats(); wakes.read()     # scx_kev's who-woke-whom counters, when pinned
        # richer per-group data from the kev_trace BPF tracepoints, when loaded (load_trace.sh)
        tsamp = kev_trace.TraceSampler() if kev_trace.available() else None
        prev, praw = kev_agent.snapshot(), raw_signals()
        slot = time.monotonic()
        while True:
            slot = max(slot + self.interval, time.monotonic())
            sampler.wait_until(slot)
            if self.stop:
                return
            cur, craw, counts = kev_agent.snapshot(), raw_signals(), sampler.counts()
            gs = sampler.groups(wakes.read())
            o = {"state": kev_agent.describe(prev, cur, "", counts),
                 "run": counts[0], "blk": counts[1], "raw": [praw, craw],
                 "groups": gs[:12] + [g for g in gs[12:] if g["sleeps_per_s"] > 50]}
            if tsamp:
                tg = tsamp.groups()
                o["tgroups"] = tg[:12] + [g for g in tg[12:] if g["sleeps_per_s"] > 50]
            prev, praw = cur, craw
            if self.ask:
                try:
                    a = kev_agent.ask_kev(kev_agent.ENDPOINT, "kev-latest", o["state"], 5,
                                          ["cosmos", "bpfland"])["answers"]
                    o["kev"] = {"choice": a["scheduler"]["choice"],
                                "p": a["scheduler"].get("probabilities"),
                                "switch_now": a["switch_now"]["noul"]}
                except Exception as e:
                    o["kev"] = {"error": str(e)}
            self.obs.append(o)

# ---- one run -------------------------------------------------------------
def killgroup(p):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(p.pid, sig)
        except ProcessLookupError:
            break
        time.sleep(0.3)
    p.wait()

def sh(cmd, out):
    return subprocess.Popen(["bash", "-c", cmd], stdin=subprocess.DEVNULL, stdout=out,
                            stderr=subprocess.STDOUT, start_new_session=True)

def run_one(wl, policy, D, limit, errlog, ask):
    fg, bg, parse, direction = WORKLOADS[wl]
    rec = {"workload": wl, "policy": policy, "time": time.strftime("%F %T"), "dir": direction}
    attach(policy, errlog)
    rejected0 = read(f"{SCX}/nr_rejected")
    time.sleep(1)
    rec["psi_before"] = float(re.search(r"avg10=([\d.]+)", read("/proc/pressure/cpu"))[1])
    obs = Observer(ask=ask); obs.start()
    b = sh(bg, subprocess.DEVNULL) if bg else None
    if b:
        time.sleep(2)
    outp = f"/tmp/oracle_{os.getpid()}.out"
    meter = Underload() if wl in LIGHT else None
    ejected = None
    with open(outp, "w") as f:
        t0 = time.monotonic(); rec["t_start"] = time.time()   # epoch, to join with the host energy log
        p = sh(fg.replace("{D}", str(D)), f)
        # children must be plain tasks, whatever this process is
        rec["child_sched"] = [os.sched_getscheduler(p.pid), os.getpriority(os.PRIO_PROCESS, p.pid)]
        while p.poll() is None and time.monotonic() - t0 < limit:
            if ejected is None and not is_running(policy):
                ejected = time.monotonic() - t0
            time.sleep(0.1)
        rec["wall"] = round(time.monotonic() - t0, 3); rec["t_end"] = time.time()
        rec["timeout"] = p.poll() is None
        if rec["timeout"]:
            subprocess.run(["sudo", "pkill", "-x", "cyclictest"])
            killgroup(p)
    if meter:
        rec["light"] = meter.result()
    if ejected is None and not is_running(policy):
        ejected = rec["wall"]
    if b:
        rec["bg_alive"] = b.poll() is None
        killgroup(b)
        subprocess.run(["pkill", "-x", "hackbench|openssl|zstd|lu.A.x|sp.A.x|ft.A.x|cg.A.x|sysbench"])
    obs.stop = True; obs.join(15)
    rec["ejected_s"] = ejected
    rec["nr_rejected"] = [rejected0, read(f"{SCX}/nr_rejected")]
    out = open(outp).read()
    os.remove(outp)
    try:
        rec["metrics"] = parse(out)
    except Exception as e:
        rec["metrics"] = None
        rec["error"] = f"{type(e).__name__}: {e}"
        rec["output"] = out[-800:]
    rec["obs"] = obs.obs
    return rec

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--D", type=int, default=12)
    ap.add_argument("--limit", type=float, default=90, help="seconds before a run is cut off")
    ap.add_argument("--workloads", default=",".join(WORKLOADS))
    ap.add_argument("--policies", default="eevdf,cosmos,bpfland,lavd")
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--no-kev", action="store_true")
    ap.add_argument("--start", type=int, default=1, help="resume: skip the cells before this number (same seed, same order)")
    ap.add_argument("--cells", default="", help="run only these workload:policy pairs, e.g. lu_5x5:cosmos,pipes:fifo")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    errlog = open(a.out + ".sched.log", "a")
    n = 0
    total = a.reps * len(a.workloads.split(",")) * len(a.policies.split(","))
    try:
        for rep in range(a.reps):   # every cell once per block, shuffled in the block
            cells = [(w, p) for w in a.workloads.split(",") for p in a.policies.split(",")]
            rng.shuffle(cells)
            for w, p in cells:
                n += 1
                if n < a.start or (a.cells and f"{w}:{p}" not in a.cells.split(",")):
                    continue
                try:
                    rec = run_one(w, p, a.D, a.limit, errlog, not a.no_kev)
                except Exception as e:
                    rec = {"workload": w, "policy": p, "error": f"harness: {e}", "metrics": None}
                rec["rep"] = rep
                with open(a.out, "a") as f:
                    f.write(json.dumps(rec) + "\n")
                m = rec.get("metrics")
                print(f"{n}/{total} {w} {p} {list(m.items())[0] if m else rec.get('error')}"
                      f"{' EJECTED' if rec.get('ejected_s') is not None else ''}"
                      f"{' TIMEOUT' if rec.get('timeout') else ''} {rec.get('wall')}s", flush=True)
    finally:
        detach()

if __name__ == "__main__":
    main()
