#!/bin/bash
# A minimal Jev request for the demo video.
curl -s https://api.typesafe.ai/v1/systemone \
  -H "content-type: application/json" \
  -H "Authorization: Bearer $(cat ~/.config/jev/key)" \
  -d '{
  "model": "jev-latest",
  "state": "Two threads take turns: each wakes the other, works 3 us, then sleeps. Four other threads never sleep.",
  "questions": {
    "pair":    {"type": "noul", "instructions": "Is pair best? pair: for two threads that take turns."},
    "bpfland": {"type": "noul", "instructions": "Is bpfland best? bpfland: for many short threads."}
  }
}' | python3 -m json.tool
