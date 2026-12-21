/* mwtest ara katmanı: her yazıcıda bir "yazıcı broker", her okuyucuda bir "okuyucu broker" thread'i. */
#define _GNU_SOURCE
#include "mwtest.h"
#include <arpa/inet.h>
#include <errno.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define QCAP 4096

typedef struct {
    mwt_msg_t buf[QCAP];
    unsigned head, tail;
    pthread_mutex_t mu;
    pthread_cond_t cv;
} queue_t;

static void q_init(queue_t *q) {
    q->head = q->tail = 0;
    pthread_mutex_init(&q->mu, NULL);
    pthread_cond_init(&q->cv, NULL);
}

static int q_push(queue_t *q, const mwt_msg_t *m) {
    pthread_mutex_lock(&q->mu);
    if (q->tail - q->head >= QCAP) { pthread_mutex_unlock(&q->mu); return -1; }
    q->buf[q->tail % QCAP] = *m;
    q->tail++;
    pthread_cond_signal(&q->cv);
    pthread_mutex_unlock(&q->mu);
    return 0;
}

static int q_pop(queue_t *q, mwt_msg_t *m, int timeout_ms) {
    struct timespec dl;
    clock_gettime(CLOCK_REALTIME, &dl);
    dl.tv_sec += timeout_ms / 1000;
    dl.tv_nsec += (long)(timeout_ms % 1000) * 1000000L;
    if (dl.tv_nsec >= 1000000000L) { dl.tv_sec++; dl.tv_nsec -= 1000000000L; }
    pthread_mutex_lock(&q->mu);
    while (q->head == q->tail) {
        if (pthread_cond_timedwait(&q->cv, &q->mu, &dl) == ETIMEDOUT) { pthread_mutex_unlock(&q->mu); return 0; }
    }
    *m = q->buf[q->head % QCAP];
    q->head++;
    pthread_mutex_unlock(&q->mu);
    return 1;
}

uint64_t mwt_now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec;
}

/* ---------------- yazıcı ---------------- */
struct mwt_writer {
    int fd;
    struct sockaddr_in dst;
    uint32_t topic, writer, node;
    uint64_t seq;
    queue_t q;
    pthread_t th;
    volatile int stop;
};

static void *writer_broker(void *arg) {
    mwt_writer *w = arg;
    mwt_msg_t m;
    while (!w->stop) {
        if (!q_pop(&w->q, &m, 200)) continue;
        m.ts[1] = mwt_now_ns();
        /* serileştirme / yönlendirme işi yerine kısa bir bekleme */
        for (volatile int i = 0; i < 2000; i++) {}
        m.ts[2] = mwt_now_ns();
        sendto(w->fd, &m, sizeof m, 0, (struct sockaddr *)&w->dst, sizeof w->dst);
    }
    return NULL;
}

mwt_writer *mwt_writer_open(const char *dst_ip, int port, uint32_t topic, uint32_t writer, uint32_t node) {
    mwt_writer *w = calloc(1, sizeof *w);
    if (!w) return NULL;
    w->fd = socket(AF_INET, SOCK_DGRAM, 0);
    w->dst.sin_family = AF_INET;
    w->dst.sin_port = htons(port);
    inet_pton(AF_INET, dst_ip, &w->dst.sin_addr);
    w->topic = topic; w->writer = writer; w->node = node;
    q_init(&w->q);
    pthread_create(&w->th, NULL, writer_broker, w);
    pthread_setname_np(w->th, "wbroker");
    return w;
}

__attribute__((noinline)) int mwt_write(mwt_writer *w, const void *data, int len) {
    mwt_msg_t m;
    memset(&m, 0, sizeof m);
    m.magic = MWT_MAGIC;
    m.topic_id = w->topic;
    m.writer_id = w->writer;
    m.src_node = w->node;
    m.seq = ++w->seq;
    if (len > (int)sizeof m.payload) len = sizeof m.payload;
    if (data && len > 0) memcpy(m.payload, data, len);
    m.ts[0] = mwt_now_ns();
    return q_push(&w->q, &m);
}

void mwt_writer_close(mwt_writer *w) {
    w->stop = 1;
    pthread_join(w->th, NULL);
    close(w->fd);
    free(w);
}

/* ---------------- okuyucu ---------------- */
struct mwt_reader {
    int fd;
    queue_t q;
    pthread_t th;
    volatile int stop;
};

static void *reader_broker(void *arg) {
    mwt_reader *r = arg;
    mwt_msg_t m;
    while (!r->stop) {
        ssize_t n = recvfrom(r->fd, &m, sizeof m, 0, NULL, NULL);
        if (n != (ssize_t)sizeof m || m.magic != MWT_MAGIC) continue;
        m.ts[3] = mwt_now_ns();
        q_push(&r->q, &m);
    }
    return NULL;
}

mwt_reader *mwt_reader_open(int port) {
    mwt_reader *r = calloc(1, sizeof *r);
    if (!r) return NULL;
    r->fd = socket(AF_INET, SOCK_DGRAM, 0);
    int one = 1;
    setsockopt(r->fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct timeval tv = {0, 200000};
    setsockopt(r->fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    struct sockaddr_in a;
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons(port);
    a.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(r->fd, (struct sockaddr *)&a, sizeof a) != 0) { close(r->fd); free(r); return NULL; }
    q_init(&r->q);
    pthread_create(&r->th, NULL, reader_broker, r);
    pthread_setname_np(r->th, "rbroker");
    return r;
}

__attribute__((noinline)) int mwt_take(mwt_reader *r, mwt_msg_t *out, int timeout_ms) {
    if (!q_pop(&r->q, out, timeout_ms)) return 0;
    out->ts[4] = mwt_now_ns();
    return 1;
}

void mwt_reader_close(mwt_reader *r) {
    r->stop = 1;
    pthread_join(r->th, NULL);
    close(r->fd);
    free(r);
}
