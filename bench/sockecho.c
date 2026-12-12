// A client process sends a request over a Unix stream socket and waits for the server
// process to echo it back, for D seconds. Separate processes and a socket, unlike
// pingpong.c (threads and pipes). Prints the same line as pingpong.
// usage: sockecho [-s BYTES] D
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define NB 200000
static unsigned long hist[NB], over;
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
static int full(int fd, char *b, int n, int rd) {
    for (int done = 0; done < n; ) {
        ssize_t k = rd ? read(fd, b + done, n - done) : write(fd, b + done, n - done);
        if (k <= 0) return 0;
        done += k;
    }
    return 1;
}
int main(int argc, char **argv) {
    int o, size = 64;
    while ((o = getopt(argc, argv, "s:")) != -1) if (o == 's') size = atoi(optarg);
    if (optind >= argc || size < 1 || size > 65536) { fprintf(stderr, "usage: sockecho [-s BYTES] D\n"); return 2; }
    double D = atof(argv[optind]);
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv)) { perror("socketpair"); return 1; }
    char *b = calloc(1, size);
    pid_t srv = fork();
    if (srv == 0) {                      // server: echo until the client closes
        close(sv[0]);
        while (full(sv[1], b, size, 1)) if (!full(sv[1], b, size, 0)) break;
        _exit(0);
    }
    close(sv[1]);
    unsigned long n = 0;
    double sum = 0, start = now(), end = start + D, t0 = start;
    while (t0 < end) {
        if (!full(sv[0], b, size, 0) || !full(sv[0], b, size, 1)) { perror("io"); return 1; }
        double t1 = now(), d = (t1 - t0) * 1e9;
        long k = (long)(d / 100);
        if (k < NB) hist[k]++; else over++;
        sum += d; n++; t0 = t1;
    }
    close(sv[0]); waitpid(srv, NULL, 0);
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
