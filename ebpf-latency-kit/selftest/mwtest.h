/*
 * mwtest: latprobe'u doğrulamak için küçük bir yazıcı/okuyucu ara katmanı.
 *
 * Mesaj düzeni (little-endian, toplam 128 bayt):
 *   off  0  u32 magic       'LATK' = 0x4B54414C
 *   off  4  u32 topic_id
 *   off  8  u32 writer_id
 *   off 12  u32 src_node
 *   off 16  u64 seq
 *   off 24  u64 ts[5]       CLOCK_REALTIME, ns
 *              ts[0] app_write  uygulama mwt_write() çağırdı
 *              ts[1] wb_in      yazıcı broker mesajı kuyruktan aldı
 *              ts[2] wb_out     yazıcı broker sendto() öncesi
 *              ts[3] rb_in      okuyucu broker recvfrom() dönüşü
 *              ts[4] rb_out     okuyucu broker mesajı uygulamaya verdi
 *   off 64  u8  payload[64]
 *
 * latprobe, mwt_take() dönüşünde 'out' parametresini okur ve son anı kendisi ölçer.
 */
#ifndef MWTEST_H
#define MWTEST_H
#include <stdint.h>

#define MWT_MAGIC 0x4B54414Cu

typedef struct {
    uint32_t magic;
    uint32_t topic_id;
    uint32_t writer_id;
    uint32_t src_node;
    uint64_t seq;
    uint64_t ts[5];
    uint8_t  payload[64];
} mwt_msg_t;

typedef struct mwt_writer mwt_writer;
typedef struct mwt_reader mwt_reader;

mwt_writer *mwt_writer_open(const char *dst_ip, int port, uint32_t topic, uint32_t writer, uint32_t node);
int         mwt_write(mwt_writer *w, const void *data, int len);
void        mwt_writer_close(mwt_writer *w);

mwt_reader *mwt_reader_open(int port);
/* 1: mesaj alındı ve *out dolduruldu, 0: zaman aşımı */
int         mwt_take(mwt_reader *r, mwt_msg_t *out, int timeout_ms);
void        mwt_reader_close(mwt_reader *r);

uint64_t    mwt_now_ns(void);
#endif
