// A client thread hands a request to a server thread through a mutex and condition
// variables (futex wake-ups, not pipes or sockets), then waits for the reply; the server
// computes W microseconds per request (-w, default 2). Runs D seconds and prints the
// same line as pingpong.c.  usage: rpc [-w US] D
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

#define NB 200000
static unsigned long hist[NB], over;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t to_srv = PTHREAD_COND_INITIALIZER, to_cli = PTHREAD_COND_INITIALIZER;
static int req, rsp, stop;
static double work_us = 2;
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
static void *server(void *a) {
    (void)a;
    pthread_mutex_lock(&mu);
    for (;;) {
        while (!req && !stop) pthread_cond_wait(&to_srv, &mu);
        if (stop) break;
        req = 0;
        pthread_mutex_unlock(&mu);
        double end = now() + work_us * 1e-6;
        while (now() < end);
        pthread_mutex_lock(&mu);
        rsp = 1;
        pthread_cond_signal(&to_cli);
    }
    pthread_mutex_unlock(&mu);
    return NULL;
}
int main(int argc, char **argv) {
    int o;
    while ((o = getopt(argc, argv, "w:")) != -1) if (o == 'w') work_us = atof(optarg);
    if (optind >= argc) { fprintf(stderr, "usage: rpc [-w US] D\n"); return 2; }
    double D = atof(argv[optind]);
    pthread_t t; pthread_create(&t, NULL, server, NULL);
    unsigned long n = 0;
    double sum = 0, start = now(), end = start + D, t0 = start;
    while (t0 < end) {
        pthread_mutex_lock(&mu);
        req = 1; pthread_cond_signal(&to_srv);
        while (!rsp) pthread_cond_wait(&to_cli, &mu);
        rsp = 0;
        pthread_mutex_unlock(&mu);
        double t1 = now(), d = (t1 - t0) * 1e9;
        long k = (long)(d / 100);
        if (k < NB) hist[k]++; else over++;
        sum += d; n++; t0 = t1;
    }
    pthread_mutex_lock(&mu); stop = 1; pthread_cond_signal(&to_srv); pthread_mutex_unlock(&mu);
    pthread_join(t, NULL);
    double el = now() - start;
    double want[] = {.50, .99, .999}; const char *nm[] = {"p50", "p99", "p999"};
    printf("roundtrips %lu rt_per_s %.0f rt_mean_us %.3f", n, n / el, sum / n / 1e3);
    for (int i = 0; i < 3; i++) {
        unsigned long k = (unsigned long)(want[i] * n), acc = 0; long j = 0;
        for (; j < NB && (acc += hist[j]) <= k; j++);
        printf(" rt_%s_us %.1f", nm[i], j < NB ? (j + 1) * 0.1 : 20000.0);
    }
    printf(" over_20ms %lu\n", over);
    return 0;
}
