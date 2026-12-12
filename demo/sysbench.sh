#!/bin/bash
# Demo workload: sysbench's threads test (24 threads repeatedly lock a shared mutex and yield the CPU), printing
# events per second every second until Ctrl-C. sysbench is one of the benchmarks in Bouron et al. (The Battle of the
# Schedulers), which ran it against MySQL; this is its built-in threads test.
# usage: demo/sysbench.sh
SB=~/.phoronix-test-suite/installed-tests/pts/sysbench-1.1.0/sysbench-1.0.20/src/sysbench
exec "$SB" --threads=24 --time=0 --report-interval=1 threads run
