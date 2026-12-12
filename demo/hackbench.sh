#!/bin/bash
# Demo workload from Bouron et al. (The Battle of the Schedulers): hackbench, 6 groups of threads passing messages
# over pipes, run again and again; prints how long each run takes. Ctrl-C stops it.
# usage: demo/hackbench.sh
trap 'echo; echo stopped; exit 0' INT TERM
echo "hackbench -p -g 6 -l 40000, repeated (lower time is better; Ctrl-C to stop)"
i=0
while true; do
  i=$((i + 1))
  t=$(hackbench -p -g 6 -l 40000 | awk '/^Time:/ {print $2}')
  printf "%s  run %3d   %6.2f s\n" "$(date +%H:%M:%S)" "$i" "$t"
done
