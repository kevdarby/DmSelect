#!/bin/bash
# Build kev_trace.bpf.o, attach its tracepoints and pin everything under /run/kev_bpf/trace/;
# the task iterator is /run/kev_bpf/trace/kt_tasks (readable by everyone).
# `load_trace.sh off` detaches it. Needs sudo.
set -e
cd "$(dirname "$0")"
D=/run/kev_bpf/trace
sudo mkdir -p /run/kev_bpf
mountpoint -q /run/kev_bpf || sudo mount -t bpf -o mode=0755 bpf /run/kev_bpf
sudo rm -rf "$D"
[ "${1:-}" = off ] && { echo "kev_trace off"; exit 0; }
VMLINUX=${VMLINUX:-../../scx/scheds/vmlinux}
[ kev_trace.bpf.o -nt kev_trace.bpf.c ] || clang -O2 -g -target bpf -D__TARGET_ARCH_x86 -I"$VMLINUX" -c kev_trace.bpf.c -o kev_trace.bpf.o
sudo /usr/sbin/bpftool prog loadall kev_trace.bpf.o "$D" autoattach
sudo chmod 0755 "$D"; sudo chmod 0444 "$D"/*
ls "$D"
