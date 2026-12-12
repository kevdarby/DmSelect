# DmSelect: Decision Model Meta Scheduler

CSE 506 final project. A userspace agent asks a decision model (Jev) to pick one of five
`sched_ext` policies from a goal written in plain English. All five policies are in one BPF
scheduler, `scx_kev`, so switching takes 0.2 ms. Report: `paper/main.pdf`.

Names: the scheduler called `scx_mux` in the paper is built as `scx_kev`, and `kev_agent/` is
the userspace agent ("Kev" in code comments).

## Requirements

- Linux 6.12+ with `sched_ext` (tested on 6.18.15, 4-vCPU VM), Rust, clang, bpftool, bpftrace,
  Python 3, passwordless sudo.
- Workloads: rt-tests (hackbench, cyclictest), openssl, zstd, and the Phoronix Test Suite with
  `pts/schbench`, `pts/sysbench` and `pts/compress-7zip` installed. NPB 3.4.1 OpenMP class A in
  `bench/src/npb-omp/bin/`, and any ~50 MB file at `bench/src/zdata.bin`.
- A Jev API key in `~/.config/jev/key`.

## Build

```sh
git clone https://github.com/sched-ext/scx.git
git -C scx checkout 5e758e9ebb4d4e207f714aa4ec4e3d2e6696534a
git -C scx apply ../patches/scx_kev.patch
(cd scx && cargo build --profile release-fast -p scx_kev -p scx_bpfland -p scx_cosmos)
for b in pingpong rpc sockecho fibo; do gcc -O2 -pthread -o bench/$b bench/$b.c; done
```

## Run

```sh
# once per boot: load the BPF task iterator that gives the agent per-thread counters
kev_agent/bpf/pin.sh
# attach the combined scheduler, starting on bpfland
sudo scx/target/release-fast/scx_kev --mode bpfland
# in another terminal: start the userspace agent, which picks the policy for the goal
python3 kev_agent/kev_agent.py --goal tail --target schbench
```

## Reproduce (from `bench/oracle`)

| Result | Record | Compute |
|---|---|---|
| Switch time | `sudo python3 switch_time.py ../../scx/target/release-fast/scx_kev` | printed |
| Overhead | `./run.sh --no-kev --reps 5 --policies bpfland,bpfland_up,cosmos,cosmos_up --workloads pp_idle,hackbench_pipe_g6,schbench_t12,sysbench_t24 --out results/ovh.jsonl` | `python3 ovh_summary.py` |
| Table 1 | `SCRIPT=live_test.py ./run.sh --held3 --modes "agent jev,fixed start,fixed best" --out results/live16.jsonl` | `python3 eval2_analysis.py` |
| Changing workload | `SCRIPT=live_test.py ./run.sh --cases phases3 --modes "agent jev,fixed cosmos,fixed bpfland,fixed beerland,fixed nest,fixed pair" --D 60 --out results/phases.jsonl` | `python3 eval2_analysis.py` |
