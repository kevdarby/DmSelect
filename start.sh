#!/bin/bash
# One-pane demo: run scx_kev with Kev choosing between cosmos and bpfland, and
# show only the eBPF debug messages (bpf_printk) from the scheduler.
# Ctrl-C stops everything and the kernel goes back to its default scheduler.
# Run whatever workload you like in another terminal.
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
KEV="$DIR/scx/target/release-fast/scx_kev"
PIDS=()

cleanup() {
	trap - INT TERM EXIT
	kill "${PIDS[@]}" 2>/dev/null
	sudo pkill -INT -x scx_kev 2>/dev/null
	sleep 1
	echo
	echo "stopped; sched_ext is now $(cat /sys/kernel/sched_ext/state)"
}
trap cleanup INT TERM EXIT

sudo true || exit 1
# Per-thread counters for the agent from a BPF task iterator (falls back to /proc without it).
"$DIR/kev_agent/bpf/pin.sh" >/dev/null || echo "kev_tasks iterator not pinned; the agent reads /proc"
# Only one process can read trace_pipe at a time.
if sudo fuser -s /sys/kernel/tracing/trace_pipe 2>/dev/null; then
	echo "trace_pipe is already being read by another terminal; stop that one (Ctrl-C) first."
	trap - INT TERM EXIT
	exit 1
fi
echo | sudo tee /sys/kernel/tracing/trace >/dev/null   # drop old messages

sudo "$KEV" --mode cosmos --print-every 500 >/dev/null 2>&1 &
for _ in $(seq 100); do
	[ -S /run/scx_kev.sock ] && [ "$(cat /sys/kernel/sched_ext/state)" = enabled ] && break
	sleep 0.2
done
[ "$(cat /sys/kernel/sched_ext/state)" = enabled ] || { echo "scx_kev failed to start"; exit 1; }

python3 "$DIR/kev_agent/kev_agent.py" --policies cosmos,bpfland --interval 3 \
	--log /dev/null >/dev/null 2>&1 &
PIDS+=($!)
# Real-time, so the agent still runs when the policy it judges is starving tasks
# the kernel kills it if it runs 1 s without sleeping.
sudo prlimit --pid "${PIDS[0]}" --rttime=1000000:2000000
sudo chrt -R -r -p 1 "${PIDS[0]}"


echo "kernel is running: $(cat /sys/kernel/sched_ext/root/ops)   (Ctrl-C to stop)"
sudo cat /sys/kernel/tracing/trace_pipe | grep --line-buffered 'scx_kev:'
