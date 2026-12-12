// SPDX-License-Identifier: GPL-2.0
/*
 * kev_trace: richer per-thread scheduling information than /proc can give, for testing
 * which information helps the decision model. Tracepoints on wakeup and context switch keep,
 * per thread (task storage):
 *   - histograms (log2 ns buckets) of: wakeup -> running delay; requeue (preempted) -> running
 *     delay; length of each run on a CPU; work between two sleeps
 *   - sleeps by kind (S: interruptible, D: uninterruptible), CPU migrations
 *   - who woke it: a thread of the same program, of another program, or the kernel
 *     (interrupt, idle or kernel thread), and the name of the last other program that did
 * A task iterator (iter/task) writes one record per thread: the kernel's own counters (as
 * kev_tasks.bpf.c) followed by the above. Load with load_trace.sh.
 */
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>

char _license[] SEC("license") = "GPL";

#define NB 24			/* bucket b: [2^(b+9), 2^(b+10)) ns, b=0 also holds < 1 us */
enum { H_WAKE, H_REQ, H_RUN, H_WORK, NH };
enum { W_SAME, W_OTHER, W_KERNEL, NW };

struct tr {
	u64 ready_ts, run_ts, work_acc;
	u32 ready_kind;		/* 0 none, 1 woken, 2 requeued */
	s32 last_cpu;
	u64 sleep_s, sleep_d, migrations;
	u64 waker[NW];
	char other_waker[16];
	u32 hist[NH][NB];
};

struct {
	__uint(type, BPF_MAP_TYPE_TASK_STORAGE);
	__uint(map_flags, BPF_F_NO_PREALLOC);
	__type(key, int);
	__type(value, struct tr);
} tr_stor SEC(".maps");

extern const int __preempt_count __ksym;

static __always_inline u32 bucket(u64 ns)
{
	u32 b = 0;
	ns >>= 10;
	while (ns && b < NB - 1) {	/* bounded: at most NB-1 steps */
		ns >>= 1;
		b++;
	}
	return b;
}

static __always_inline struct tr *get(struct task_struct *p)
{
	if (!p || !p->pid)
		return NULL;
	return bpf_task_storage_get(&tr_stor, p, NULL, BPF_LOCAL_STORAGE_GET_F_CREATE);
}

static __always_inline bool in_irq_ctx(void)
{
	const int *pc = bpf_this_cpu_ptr(&__preempt_count);
	/* HARDIRQ_MASK | NMI_MASK | SOFTIRQ_OFFSET (serving a softirq) */
	return pc && (*pc & (0x000f0000 | 0x00f00000 | 0x00000100));
}

static __always_inline void woken(struct task_struct *p)
{
	struct tr *t = get(p);
	struct task_struct *w = bpf_get_current_task_btf();
	u32 k;

	if (!t)
		return;
	t->ready_ts = bpf_ktime_get_ns();
	t->ready_kind = 1;
	if (in_irq_ctx() || !w->pid || (w->flags & 0x00200000))
		k = W_KERNEL;
	else if (w->tgid == p->tgid || !__builtin_memcmp(w->comm, p->comm, 15))
		k = W_SAME;
	else {
		k = W_OTHER;
		__builtin_memcpy(t->other_waker, w->comm, 16);
	}
	t->waker[k]++;
}

SEC("tp_btf/sched_wakeup")
int BPF_PROG(kt_wakeup, struct task_struct *p)
{
	woken(p);
	return 0;
}

SEC("tp_btf/sched_wakeup_new")
int BPF_PROG(kt_wakeup_new, struct task_struct *p)
{
	woken(p);
	return 0;
}

SEC("tp_btf/sched_switch")
int BPF_PROG(kt_switch, bool preempt, struct task_struct *prev, struct task_struct *next,
	     unsigned int prev_state)
{
	u64 now = bpf_ktime_get_ns();
	s32 cpu = bpf_get_smp_processor_id();
	struct tr *t;

	if ((t = get(prev)) && t->run_ts) {
		u64 run = now - t->run_ts;
		t->hist[H_RUN][bucket(run)]++;
		t->work_acc += run;
		t->run_ts = 0;
		if (prev_state & 0xff) {	/* went to sleep */
			t->hist[H_WORK][bucket(t->work_acc)]++;
			t->work_acc = 0;
			if (prev_state & 2)
				t->sleep_d++;
			else
				t->sleep_s++;
			t->ready_kind = 0;
		} else {			/* preempted or yielded: still runnable */
			t->ready_ts = now;
			t->ready_kind = 2;
		}
	}
	if ((t = get(next))) {
		if (t->ready_kind && t->ready_ts && now > t->ready_ts)
			t->hist[t->ready_kind == 1 ? H_WAKE : H_REQ][bucket(now - t->ready_ts)]++;
		t->ready_kind = 0;
		t->run_ts = now;
		if (t->last_cpu >= 0 && t->last_cpu != cpu && t->last_cpu)
			t->migrations++;
		t->last_cpu = cpu;
	}
	return 0;
}

/* Keep in step with kev_trace.py. */
struct rec {
	u32 tid, tgid, flags;
	s32 nice;
	u32 state, pad;
	u64 run_ns, wait_ns, slices, nvcsw, nivcsw, utime_ns, stime_ns;
	char comm[16];
	struct tr tr;
};

struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, 1);
	__type(key, u32);
	__type(value, struct rec);
} scratch SEC(".maps");

SEC("iter/task")
int kt_tasks(struct bpf_iter__task *ctx)
{
	struct task_struct *p = ctx->task;
	u32 zero = 0;
	struct rec *rp = bpf_map_lookup_elem(&scratch, &zero);
	struct tr *t;

	if (!p || !rp)
		return 0;
#define r (*rp)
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
	t = bpf_task_storage_get(&tr_stor, p, NULL, 0);
	if (t)
		__builtin_memcpy(&r.tr, t, sizeof(r.tr));
	else
		__builtin_memset(&r.tr, 0, sizeof(r.tr));
	bpf_seq_write(ctx->meta->seq, rp, sizeof(*rp));
	return 0;
#undef r
}
