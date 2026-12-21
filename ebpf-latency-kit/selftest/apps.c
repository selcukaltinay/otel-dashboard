/*
 * mwt_pub: ./mwt_pub <hedef_ip> <port> <topic_id> <writer_id> <src_node> <msj/sn> [süre_sn]
 * mwt_sub: ./mwt_sub <port> [süre_sn]
 *
 * mwt_sub, mwt_take() dönüşünden hemen sonra kendi ölçtüğü uçtan uca gecikmeyi
 * (ts[0] → şimdi) toplar ve her 5 saniyede p50/p99/p99.9 yazar. Bu değerler,
 * latprobe'un bulduğu sonuçlarla karşılaştırmak için "doğru cevaptır".
 */
#define _GNU_SOURCE
#include "mwtest.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef MWT_PUB
int main(int argc, char **argv) {
    if (argc < 7) { fprintf(stderr, "kullanım: %s <ip> <port> <topic> <writer> <node> <msj/sn> [süre]\n", argv[0]); return 2; }
    int rate = atoi(argv[6]);
    int dur = argc > 7 ? atoi(argv[7]) : 0;
    mwt_writer *w = mwt_writer_open(argv[1], atoi(argv[2]), atoi(argv[3]), atoi(argv[4]), atoi(argv[5]));
    if (!w) { perror("writer"); return 1; }
    char payload[64];
    memset(payload, 'x', sizeof payload);
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    long step = rate > 0 ? 1000000000L / rate : 1000000L;
    uint64_t start = mwt_now_ns();
    for (;;) {
        mwt_write(w, payload, sizeof payload);
        next.tv_nsec += step;
        while (next.tv_nsec >= 1000000000L) { next.tv_sec++; next.tv_nsec -= 1000000000L; }
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        if (dur && mwt_now_ns() - start > (uint64_t)dur * 1000000000ull) break;
    }
    mwt_writer_close(w);
    return 0;
}
#endif

#ifdef MWT_SUB
static int cmp_u64(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

static double pct(uint64_t *v, size_t n, double p) {
    if (!n) return 0;
    size_t i = (size_t)(p * (double)n);
    if (i >= n) i = n - 1;
    return v[i] / 1000.0; /* µs */
}

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "kullanım: %s <port> [süre]\n", argv[0]); return 2; }
    int dur = argc > 2 ? atoi(argv[2]) : 0;
    mwt_reader *r = mwt_reader_open(atoi(argv[1]));
    if (!r) { perror("reader"); return 1; }
    size_t cap = 1 << 20, n = 0;
    uint64_t *lat = malloc(cap * sizeof *lat);
    uint64_t start = mwt_now_ns(), last = start;
    mwt_msg_t m;
    for (;;) {
        if (mwt_take(r, &m, 200)) {
            uint64_t now = mwt_now_ns();
            if (n < cap && now > m.ts[0]) lat[n++] = now - m.ts[0];
        }
        uint64_t now = mwt_now_ns();
        if (now - last > 5000000000ull) {
            qsort(lat, n, sizeof *lat, cmp_u64);
            printf("mwt_sub: %zu mesaj  uctan uca p50 %.1f us  p99 %.1f us  p99.9 %.1f us\n",
                   n, pct(lat, n, .5), pct(lat, n, .99), pct(lat, n, .999));
            fflush(stdout);
            n = 0;
            last = now;
        }
        if (dur && now - start > (uint64_t)dur * 1000000000ull) break;
    }
    mwt_reader_close(r);
    return 0;
}
#endif
