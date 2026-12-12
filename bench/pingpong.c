// Threads pass a token (1 byte, or -s B) over pipes for D seconds; thread 0 times each round.
//   default: two threads ping-pong; thread 0 writes, then blocks until the other answers.
//   -w US: each thread computes US microseconds after it gets the token; thread 0 does its share
//          *after* passing the token on, so the two could work at the same time on two CPUs.
//   -r N:  N threads in a ring (0 -> 1 -> ... -> N-1 -> 0) instead of a pair.
//   -s B:  messages of B bytes instead of 1 (each read waits for the whole message).
// Prints round trips done and the round-trip time distribution.
// usage: pingpong [-w US] [-r N] [-s B] D [cpu0 cpu1 ...]   (cpus: pin each thread; -1 or absent: no pinning)
#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define NB 200000                 // histogram buckets of 100 ns: up to 20 ms
#define MAXT 16
static int fd[MAXT][2];           // fd[i]: pipe into thread i
static int nthr = 2, cpus[MAXT];
static double work_us;
static int msg = 1;
#define MAXMSG 65536
static unsigned long hist[NB], over;

static void pin(int cpu) {
    if (cpu < 0) return;
    cpu_set_t s; CPU_ZERO(&s); CPU_SET(cpu, &s);
    if (pthread_setaffinity_np(pthread_self(), sizeof s, &s)) { perror("affinity"); exit(1); }
}
static double now(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}
static void spin(void) {
    if (work_us <= 0) return;
    double end = now() + work_us * 1e-6;
    while (now() < end);
}
// one message: msg bytes, the first one 0 to stop
static int get(int f, char *b) {
    for (int got = 0; got < msg; ) {
        ssize_t n = read(f, b + got, msg - got);
        if (n <= 0) return 0;
        got += n;
    }
    return 1;
}
static int put(int f, char *b) { return write(f, b, msg) == msg; }
static void *relay(void *arg) {
    long i = (long)arg;
    pin(cpus[i]);
    static __thread char b[MAXMSG];
    while (get(fd[i][0], b) && b[0]) {
        spin();
        if (!put(fd[(i + 1) % nthr][1], b)) break;
    }
    if (i + 1 < nthr) { b[0] = 0; put(fd[i + 1][1], b); }   // pass the stop on
    return NULL;
}
int main(int argc, char **argv) {
    int o;
    while ((o = getopt(argc, argv, "w:r:s:")) != -1) {
        if (o == 'w') work_us = atof(optarg);
        else if (o == 'r') nthr = atoi(optarg);
        else if (o == 's') msg = atoi(optarg);
        else { fprintf(stderr, "usage: pingpong [-w US] [-r N] [-s B] D [cpu0 cpu1 ...]\n"); return 2; }
    }
    if (optind >= argc || nthr < 2 || nthr > MAXT || msg < 1 || msg > MAXMSG) { fprintf(stderr, "usage: pingpong [-w US] [-r N] [-s B] D [cpu0 cpu1 ...]\n"); return 2; }
    double D = atof(argv[optind]);
    for (int i = 0; i < nthr; i++) {
        cpus[i] = optind + 1 + i < argc ? atoi(argv[optind + 1 + i]) : -1;
        if (pipe(fd[i])) { perror("pipe"); return 1; }
    }
    pthread_t t[MAXT];
    for (long i = 1; i < nthr; i++) pthread_create(&t[i], NULL, relay, (void *)i);
    pin(cpus[0]);
    static char b[MAXMSG];
    memset(b, 1, sizeof b);
    unsigned long n = 0;
    double sum = 0, start = now(), end = start + D, t0 = start;
    while (t0 < end) {
        if (!put(fd[1][1], b)) { perror("io"); return 1; }
        spin();                                   // thread 0's share, overlapping the others'
        if (!get(fd[0][0], b)) { perror("io"); return 1; }
        double t1 = now(), d = (t1 - t0) * 1e9;
        long bk = (long)(d / 100);
        if (bk < NB) hist[bk]++; else over++;
        sum += d; n++; t0 = t1;
    }
    b[0] = 0; if (!put(fd[1][1], b)) return 1;
    for (int i = 1; i < nthr; i++) pthread_join(t[i], NULL);
    double el = now() - start;
    // percentiles; over-range samples count as above every bucket
    double want[] = {.50, .99, .999}; const char *nm[] = {"p50", "p99", "p999"};
    printf("roundtrips %lu rt_per_s %.0f rt_mean_us %.3f", n, n / el, sum / n / 1e3);
    for (int i = 0; i < 3; i++) {
        unsigned long k = (unsigned long)(want[i] * n), acc = 0; long b = 0;
        for (; b < NB && (acc += hist[b]) <= k; b++);
        printf(" rt_%s_us %.1f", nm[i], b < NB ? (b + 1) * 0.1 : 20000.0);
    }
    printf(" over_20ms %lu\n", over);
    return 0;
}
