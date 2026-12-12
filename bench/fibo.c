// fibo: CPU-bound benchmark. Spawns T threads that each compute fib(N)
// recursively, and prints the wall-clock time. Use more threads than CPUs so
// the scheduler has to time-slice. Report 1/time as the score.
//   usage: fibo [threads=16] [n=36]
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static int n_arg;

static unsigned long fib(int n) { return n < 2 ? n : fib(n - 1) + fib(n - 2); }

static void *worker(void *arg)
{
	*(unsigned long *)arg = fib(n_arg);
	return NULL;
}

int main(int argc, char **argv)
{
	int threads = argc > 1 ? atoi(argv[1]) : 16;
	n_arg = argc > 2 ? atoi(argv[2]) : 36;
	pthread_t *tid = calloc(threads, sizeof(*tid));
	unsigned long *res = calloc(threads, sizeof(*res));
	struct timespec a, b;

	clock_gettime(CLOCK_MONOTONIC, &a);
	for (int i = 0; i < threads; i++)
		pthread_create(&tid[i], NULL, worker, &res[i]);
	for (int i = 0; i < threads; i++)
		pthread_join(tid[i], NULL);
	clock_gettime(CLOCK_MONOTONIC, &b);

	double secs = (b.tv_sec - a.tv_sec) + (b.tv_nsec - a.tv_nsec) / 1e9;
	printf("fibo threads=%d n=%d fib=%lu time=%.3f s score=%.4f\n",
	       threads, n_arg, res[0], secs, 1.0 / secs);
	return 0;
}
