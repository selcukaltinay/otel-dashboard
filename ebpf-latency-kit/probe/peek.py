#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
peek: bir fonksiyonun argümanının gösterdiği belleği döker, timestamp gibi görünen alanları bulur.
Kendi kütüphanenizin mesaj düzenini çıkarmak (config'teki 'off' değerleri) için kullanın.

  sudo ./probe/peek.py /opt/mw/lib/libreader.so mw_take --path arg1 --at return --bytes 128 --count 5
  sudo ./probe/peek.py /opt/mw/lib/libreader.so mw_take --path arg1 '*' +16 --at return

Çıktıda her örnek için onaltılık döküm ve şu ana ±1 gün yakın CLOCK_REALTIME değerleri
(ns, µs, ms birimlerinde) ofsetleriyle listelenir. Birden fazla örnekte artan değerler
timestamp ya da sıra numarası adayıdır.
"""
from __future__ import print_function

import argparse
import ctypes as ct
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from latprobe import rt_minus_mono  # noqa: E402

SRC = r"""
#include <uapi/linux/ptrace.h>
#define NB __NB__
struct ev_t { u64 kt; u32 tgid; u32 pad; u8 d[NB]; };
BPF_PERCPU_ARRAY(scratch, struct ev_t, 1);
BPF_HASH(argp, u64, u64, 4096);
BPF_PERF_OUTPUT(events);
static __always_inline int emit(struct pt_regs *ctx, u64 p) {
    u32 z = 0;
    struct ev_t *e = scratch.lookup(&z);
    if (!e) return 0;
__STEPS__
    if (p == 0) return 0;
    if (bpf_probe_read(e->d, NB, (void *)p) != 0) return 0;
    e->kt = bpf_ktime_get_ns();
    e->tgid = bpf_get_current_pid_tgid() >> 32;
    events.perf_submit(ctx, e, sizeof(*e));
    return 0;
}
int on_entry(struct pt_regs *ctx) {
    u64 p = __ARG__;
__ENTRY__
}
int on_ret(struct pt_regs *ctx) {
__RET__
}
"""


def main():
    ap = argparse.ArgumentParser(description="fonksiyon argümanı belleğini dök")
    ap.add_argument("binary")
    ap.add_argument("symbol")
    ap.add_argument("--path", nargs="+", default=["arg0"], help="arg0..arg5|ret, ardından '*' ya da +N adımları")
    ap.add_argument("--at", choices=("entry", "return"), default="entry")
    ap.add_argument("--bytes", type=int, default=128)
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--pid", type=int, default=-1)
    a = ap.parse_args()

    nb = max(8, min(512, (a.bytes + 7) // 8 * 8))
    first = a.path[0]
    steps = []
    for st in a.path[1:]:
        if st == "*":
            steps.append("    if (bpf_probe_read(&p, sizeof(p), (void *)p) != 0) return 0;")
        elif st.startswith("+"):
            steps.append("    p += %d;" % int(st[1:]))
        else:
            sys.exit("path adımı '*' ya da +N olmalı")
    if first == "ret":
        if a.at != "return":
            sys.exit("--path ret için --at return gerekli")
        arg, entry, ret = "0", "    return 0;", "    return emit(ctx, PT_REGS_RC(ctx));"
    else:
        n = int(first[3]) + 1
        arg = "PT_REGS_PARM%d(ctx)" % n
        if a.at == "entry":
            entry, ret = "    return emit(ctx, p);", "    return 0;"
        else:
            entry = "    u64 k = (u32)bpf_get_current_pid_tgid();\n    argp.update(&k, &p);\n    return 0;"
            ret = ("    u64 k = (u32)bpf_get_current_pid_tgid();\n    u64 *pp = argp.lookup(&k);\n"
                   "    if (!pp) return 0;\n    u64 p = *pp;\n    argp.delete(&k);\n    return emit(ctx, p);")
    src = (SRC.replace("__NB__", str(nb)).replace("__STEPS__", "\n".join(steps))
           .replace("__ARG__", arg).replace("__ENTRY__", entry).replace("__RET__", ret))

    if os.environ.get("PEEK_DRY"):
        sys.stdout.write(src)
        return
    from bcc import BPF
    b = BPF(text=src)
    b.attach_uprobe(name=a.binary, sym=a.symbol, fn_name="on_entry", pid=a.pid)
    if a.at == "return":
        b.attach_uretprobe(name=a.binary, sym=a.symbol, fn_name="on_ret", pid=a.pid)

    class Ev(ct.Structure):
        _fields_ = [("kt", ct.c_uint64), ("tgid", ct.c_uint32), ("pad", ct.c_uint32), ("d", ct.c_uint8 * nb)]

    off = rt_minus_mono()
    seen = {"n": 0}
    prev = {}

    def on_ev(cpu, data, size):
        e = ct.cast(data, ct.POINTER(Ev)).contents
        d = bytes(bytearray(e.d))
        now = e.kt + off
        seen["n"] += 1
        print("\n#%d  pid %d  probe anı %d ns (realtime)" % (seen["n"], e.tgid, now))
        for i in range(0, nb, 16):
            chunk = d[i:i + 16]
            print("  %04x  %-48s %s" % (i, " ".join("%02x" % c for c in bytearray(chunk)),
                                         "".join(chr(c) if 32 <= c < 127 else "." for c in bytearray(chunk))))
        for o in range(0, nb - 7, 4):
            v = struct.unpack_from("<Q", d, o)[0]
            for unit, mul in (("ns", 1), ("us", 1000), ("ms", 1000000)):
                ns = v * mul
                if abs(now - ns) < 86400 * 10 ** 9:
                    print("    off %-4d u64 %s: şimdiden %+.3f ms önce" % (o, unit, (now - ns) / 1e6))
            if o in prev and prev[o] < v <= prev[o] + 1000:
                print("    off %-4d u64 önceki örnekten +%d arttı (sıra no adayı)" % (o, v - prev[o]))
            prev[o] = v
        if seen["n"] >= a.count:
            raise SystemExit(0)

    b["events"].open_perf_buffer(on_ev)
    print("%s:%s dinleniyor (%s, %d bayt)... Ctrl-C" % (a.binary, a.symbol, a.at, nb))
    try:
        while True:
            b.perf_buffer_poll(timeout=1000)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
