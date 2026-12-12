#!/bin/bash
# Run oracle.py at real-time priority (its load is still started as normal tasks).
# usage: ./run.sh --reps 3 --out results/pilot.jsonl ...
cd "$(dirname "$0")"
exec sudo chrt -R -r 1 runuser -u "$USER" -- env HOME="$HOME" PATH="$PATH" ${KEV_BIN:+KEV_BIN="$KEV_BIN"} python3 -u "${SCRIPT:-oracle.py}" "$@"
