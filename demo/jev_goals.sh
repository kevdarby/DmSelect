#!/bin/bash
# Same system, two goals: what Jev answers when the user asks for throughput vs for one program's latency.
# usage: jev_goals.sh throughput|latency
case "$1" in
  throughput) GOAL="Goal: finish all the work in as little total time as possible." ;;
  latency)    GOAL="Goal: keep the slowest 1% of Group A's responses as fast as possible, even if total work slows down." ;;
  *) echo "usage: $0 throughput|latency"; exit 2 ;;
esac
curl -s https://api.typesafe.ai/v1/systemone \
  -H "content-type: application/json" \
  -H "Authorization: Bearer $(cat ~/.config/jev/key)" \
  -d '{
  "model": "jev-latest",
  "state": "Group A: 4 threads that each work 50 us per request, then sleep. Group B: 8 threads that never sleep and keep all 4 CPUs busy. '"$GOAL"'",
  "questions": {
    "cosmos":  {"type": "noul", "instructions": "Is cosmos best? cosmos: long time slices, so busy threads get the most work done. Avoid when a short thread must respond quickly."},
    "bpfland": {"type": "noul", "instructions": "Is bpfland best? bpfland: wakes short threads quickly, even if busy threads get less done. Avoid when only total work matters."}
  }
}' | python3 -m json.tool
