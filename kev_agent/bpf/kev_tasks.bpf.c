// SPDX-License-Identifier: GPL-2.0
/*
 * kev_tasks: a BPF task iterator that writes one fixed-size record per thread with the
 * kernel's own scheduling counters, the same fields /proc/<tid>/{stat,schedstat,status}
 * format as text. Pinned in a bpffs, each read of the pin walks every thread in the
 * kernel in one pass, so kev_agent no longer opens three /proc files per thread.
 * It only reads; it is not part of any scheduler and works whatever scheduler runs.
 *
 *   build: clang -O2 -g -target bpf -I<dir with vmlinux.h> -c kev_tasks.bpf.c -o kev_tasks.bpf.o
 *   pin:   bpftool iter pin kev_tasks.bpf.o /run/kev_bpf/tasks   (see pin.sh)
 */
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_core_read.h>

char _license[] SEC("license") = "GPL";

/* Keep in step with REC in kev_agent.py. */
struct kev_task_rec {
	u32 tid, tgid;
	u32 flags;		/* PF_* (PF_KTHREAD = 0x00200000) */
	s32 nice;
	u32 state;		/* __state: 0 running/runnable, 2 uninterruptible (D) */
	u32 pad;
	u64 run_ns;		/* se.sum_exec_runtime: schedstat field 1 */
	u64 wait_ns;		/* sched_info.run_delay: schedstat field 2 */
	u64 slices;		/* sched_info.pcount: schedstat field 3 */
	u64 nvcsw, nivcsw;	/* voluntary / involuntary context switches */
	u64 utime_ns, stime_ns;
	char comm[16];
};

SEC("iter/task")
int kev_tasks(struct bpf_iter__task *ctx)
{
	struct task_struct *p = ctx->task;
	struct kev_task_rec r = {};

	if (!p)
		return 0;
	r.tid = p->pid;
	r.tgid = p->tgid;
	r.flags = p->flags;
	r.nice = p->static_prio - 120;
	r.state = p->__state;
	r.run_ns = p->se.sum_exec_runtime;
	r.wait_ns = p->sched_info.run_delay;
	r.slices = p->sched_info.pcount;
	r.nvcsw = p->nvcsw;
	r.nivcsw = p->nivcsw;
	r.utime_ns = p->utime;
	r.stime_ns = p->stime;
	__builtin_memcpy(r.comm, p->comm, sizeof(r.comm));
	bpf_seq_write(ctx->meta->seq, &r, sizeof(r));
	return 0;
}
