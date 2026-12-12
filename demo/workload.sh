#!/bin/bash
# Demo workload: 4 CPU hogs (openssl, never sleep) plus a ping-pong (two threads passing a 16-byte message back and
# forth). Prints the ping-pong's round trips per second every 2 s. Ctrl-C stops everything.
# usage: demo/workload.sh [hogs]   (default 4)
HOGS=${1:-4}
DIR=$(cd "$(dirname "$0")/.." && pwd)
setsid openssl speed -multi "$HOGS" -seconds 3600 -bytes 16384 -evp sha256 > /dev/null 2>&1 &
HOG_PID=$!     # setsid: the hogs (openssl forks one child per hog) get their own process group
trap 'kill -- -$HOG_PID 2>/dev/null; echo; echo stopped; exit 0' INT TERM
echo "started $HOGS CPU hogs; ping-pong round trips every 2 s (Ctrl-C to stop)"
while true; do
  "$DIR/bench/pingpong" -s 16 2 | awk '{printf "%s  round trips/s: %8d   avg round trip: %8.1f us\n", strftime("%H:%M:%S"), $4, $6}'
done
