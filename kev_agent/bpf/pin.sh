#!/bin/bash
# Build kev_tasks.bpf.o if needed and pin it at /run/kev_bpf/tasks, readable by everyone.
# Needs root (sudo). Run once per boot; kev_agent.py falls back to /proc without it.
set -e
cd "$(dirname "$0")"
VMLINUX=${VMLINUX:-../../scx/scheds/vmlinux}
[ kev_tasks.bpf.o -nt kev_tasks.bpf.c ] || clang -O2 -g -target bpf -I"$VMLINUX" -c kev_tasks.bpf.c -o kev_tasks.bpf.o
sudo mkdir -p /run/kev_bpf
mountpoint -q /run/kev_bpf || sudo mount -t bpf -o mode=0755 bpf /run/kev_bpf
sudo rm -f /run/kev_bpf/tasks
sudo /usr/sbin/bpftool iter pin kev_tasks.bpf.o /run/kev_bpf/tasks
sudo chmod 0444 /run/kev_bpf/tasks
echo "pinned /run/kev_bpf/tasks"
