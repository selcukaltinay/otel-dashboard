#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
latprobe: veride gömülü ara timestamp'leri eBPF ile okuyup segment gecikmelerini ölçer.

Hedef: RHEL 8.5 (çekirdek 4.18.0-348), python3.6, python3-bcc 0.19.
Yapılandırma JSON'dur (bkz. config.example.json). Ayrıntılar: ../README.md

Modlar
  events  Her mesaj (ya da her N. mesaj) kullanıcı alanına gelir. UI'ya örnek akışı.
  hist    Segmentler çekirdekte hesaplanır, log histogramlarda toplanır. Yüksek hızlar için.

Örnekler
  sudo ./latprobe.py -c config.json --dry-run          # üretilen BPF C'yi göster
  sudo ./latprobe.py -c config.json --out run1.jsonl
  sudo ./latprobe.py -c config.json --mode hist --kernel --send 10.0.0.5:7700
"""
from __future__ import print_function

import argparse
import ctypes as ct
import json
import os
import queue
import re
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

VERSION = "1.0"

# --------------------------------------------------------------------------- saat
CLOCK_REALTIME = 0
CLOCK_MONOTONIC = 1


class _Timespec(ct.Structure):
    _fields_ = [("tv_sec", ct.c_long), ("tv_nsec", ct.c_long)]


_librt = None


def clock_ns(clk):
    global _librt
    if _librt is None:
        try:
            _librt = ct.CDLL("librt.so.1", use_errno=True)
        except OSError:
            _librt = ct.CDLL("libc.so.6", use_errno=True)
    ts = _Timespec()
    if _librt.clock_gettime(clk, ct.byref(ts)) != 0:
        raise OSError(ct.get_errno(), "clock_gettime")
    return ts.tv_sec * 1000000000 + ts.tv_nsec


def rt_minus_mono():
    """CLOCK_REALTIME - CLOCK_MONOTONIC (ns). bpf_ktime_get_ns() monotonic saat verir."""
    best = None
    for _ in range(9):
        m1 = clock_ns(CLOCK_MONOTONIC)
        r = clock_ns(CLOCK_REALTIME)
        m2 = clock_ns(CLOCK_MONOTONIC)
        w = m2 - m1
        if best is None or w < best[0]:
            best = (w, r - (m1 + m2) // 2)
    return best[1]


def chrony_offset_us():
    """chronyc tracking 'System time' sapması (µs). chrony yoksa None."""
    try:
        out = subprocess.check_output(["chronyc", "-c", "tracking"], stderr=subprocess.DEVNULL, timeout=2)
        f = out.decode("utf-8", "replace").strip().split(",")
        return float(f[4]) * 1e6
    except Exception:
        return None


# --------------------------------------------------------------------------- histogram
# Kova düzeni BPF tarafındakiyle aynı: d<4 -> d, değilse floor(log2 d)*4 + sonraki 2 bit.
# Çözünürlük oktav başına 4 kova (~%19).
NEG_SLOT = 0xFFFF


def slot_of(d):
    if d < 4:
        return int(d)
    l = d.bit_length() - 1
    return l * 4 + ((d >> (l - 2)) & 3)


def slot_bounds(s):
    if s < 4:
        return float(s), float(s + 1)
    l, sub = divmod(s, 4)
    step = 1 << (l - 2)
    lo = (1 << l) + sub * step
    return float(lo), float(lo + step)


def slot_mid_ms(s):
    lo, hi = slot_bounds(s)
    return ((lo * hi) ** 0.5 if lo > 0 else hi / 2) / 1e6


def hist_pcts(pairs, ps=(0.5, 0.9, 0.99, 0.999)):
    """pairs: [(değer, adet)] -> {p: değer}"""
    pairs = sorted(pairs)
    tot = sum(c for _, c in pairs)
    out = {}
    if tot <= 0:
        return out, 0
    for p in ps:
        k, acc = p * tot, 0
        for v, c in pairs:
            acc += c
            if acc >= k:
                out[p] = v
                break
    return out, tot


# --------------------------------------------------------------------------- yapılandırma
TYPES = {"u8": ("<B", 1), "u16": ("<H", 2), "u32": ("<I", 4), "u64": ("<Q", 8),
         "s32": ("<i", 4), "s64": ("<q", 8)}
UNITS = {"ns": 1, "us": 1000, "ms": 1000000}
CTYPE = {"u8": "u8", "u16": "u16", "u32": "u32", "u64": "u64", "s32": "s32", "s64": "s64"}


class ConfigError(Exception):
    pass


def load_config(path):
    with open(path, "r") as f:
        cfg = json.load(f)
    msg = cfg.get("message") or {}
    fields = msg.get("fields") or {}
    tss = msg.get("timestamps") or []
    if not tss:
        raise ConfigError("message.timestamps boş: en az bir timestamp alanı tanımlayın")
    for name, fd in list(fields.items()) + [(t.get("name"), t) for t in tss]:
        if not name:
            raise ConfigError("isimsiz alan var")
        if fd.get("type", "u64") not in TYPES:
            raise ConfigError("%s: bilinmeyen tip %r" % (name, fd.get("type")))
        if not isinstance(fd.get("off"), int) or fd["off"] < 0:
            raise ConfigError("%s: 'off' (bayt ofseti) negatif olmayan tamsayı olmalı" % name)
    unit = msg.get("unit", "ns")
    if unit not in UNITS:
        raise ConfigError("message.unit ns|us|ms olmalı")
    clock = msg.get("clock", "realtime")
    if clock not in ("realtime", "monotonic"):
        raise ConfigError("message.clock realtime|monotonic olmalı")
    names = [t["name"] for t in tss]
    valid = set(names) | {"@probe"}
    segs = cfg.get("segments") or [[names[i] + "→" + names[i + 1], names[i], names[i + 1]] for i in range(len(names) - 1)] + [[names[-1] + "→alım", names[-1], "@probe"]]
    for s in segs:
        if len(s) != 3 or s[1] not in valid or s[2] not in valid:
            raise ConfigError("segments girdisi [ad, başlangıç, bitiş] olmalı ve tanımlı timestamp adlarını kullanmalı: %r" % (s,))
    ui = cfg.get("ui") or {}
    for k in ("pub", "transfer", "deliver"):
        if k in ui and (ui[k][0] not in valid or ui[k][1] not in valid):
            raise ConfigError("ui.%s geçersiz timestamp adı" % k)
    probes = cfg.get("receive_probes") or []
    if not probes:
        raise ConfigError("receive_probes boş: en az bir okuma fonksiyonu tanımlayın")
    for p in probes:
        for k in ("name", "binary", "symbol"):
            if not p.get(k):
                raise ConfigError("receive_probes: '%s' eksik" % k)
        at = p.get("at", "entry")
        if at not in ("entry", "return"):
            raise ConfigError("%s: at entry|return olmalı" % p["name"])
        path = p.get("path") or ["arg0"]
        if not re.match(r"^(arg[0-5]|ret)$", path[0]):
            raise ConfigError("%s: path ilk adımı arg0..arg5 ya da ret olmalı" % p["name"])
        if path[0] == "ret" and at != "return":
            raise ConfigError("%s: path 'ret' ile başlıyorsa at=return olmalı" % p["name"])
        for st in path[1:]:
            if not re.match(r"^(\*|\+\d+)$", st):
                raise ConfigError("%s: path adımı '*' ya da '+N' olmalı: %r" % (p["name"], st))
        rk = p.get("retval_ok")
        if rk and not re.match(r"^(>|>=|==|!=|<|<=)-?\d+$", rk.replace(" ", "")):
            raise ConfigError("%s: retval_ok örn. '>0'" % p["name"])
        if rk and at != "return":
            raise ConfigError("%s: retval_ok yalnızca at=return ile" % p["name"])
    m = msg.get("match")
    if m and (m.get("type", "u32") not in TYPES or not isinstance(m.get("off"), int)):
        raise ConfigError("message.match: off ve type gerekli")
    cfg["_segs"] = segs
    cfg["_tsnames"] = names
    return cfg


def nbytes(cfg):
    msg = cfg["message"]
    ends = [f["off"] + TYPES[f.get("type", "u64")][1] for f in list((msg.get("fields") or {}).values()) + msg["timestamps"]]
    if msg.get("match"):
        ends.append(msg["match"]["off"] + TYPES[msg["match"].get("type", "u32")][1])
    n = max(ends)
    n = (n + 7) // 8 * 8
    if n > 512:
        raise ConfigError("okunacak başlık %d bayt; 512 bayttan büyük olamaz" % n)
    return n


def hist_seg_list(cfg):
    """hist modunda çekirdekte hesaplanan segmentler: kullanıcı segmentleri + ui eşleşmeleri + e2e"""
    out = [(s[0], s[1], s[2]) for s in cfg["_segs"]]
    ui = cfg.get("ui") or {}
    for k in ("pub", "transfer", "deliver"):
        if k in ui:
            out.append(("@" + k, ui[k][0], ui[k][1]))
    names = cfg["_tsnames"]
    out.append(("@e2e", names[0], "@probe"))
    return out


# --------------------------------------------------------------------------- BPF C üretimi
C_COMMON = r"""
#include <uapi/linux/ptrace.h>

#define NB __NB__
struct ev_t {
    u64 kt;
    u32 tgid;
    u32 tid;
    u32 probe;
    u32 pad;
    u8  d[NB];
};
BPF_PERCPU_ARRAY(scratch, struct ev_t, 1);
BPF_HASH(argp, u64, u64, 65536);
BPF_ARRAY(cfg, s64, 4);
BPF_PERCPU_ARRAY(seen, u64, 8);

static __always_inline void cnt(u32 i) {
    u64 *v = seen.lookup(&i);
    if (v) (*v)++;
}

static __always_inline u32 flog2(u64 v) {
    u32 r = 0;
    if (v >> 32) { v >>= 32; r += 32; }
    if (v >> 16) { v >>= 16; r += 16; }
    if (v >> 8)  { v >>= 8;  r += 8; }
    if (v >> 4)  { v >>= 4;  r += 4; }
    if (v >> 2)  { v >>= 2;  r += 2; }
    if (v >> 1)  { r += 1; }
    return r;
}

static __always_inline u16 slot_of(u64 d) {
    if (d < 4) return (u16)d;
    u32 l = flog2(d);
    return (u16)(l * 4 + ((d >> (l - 2)) & 3));
}
"""

C_EVENTS = r"""
BPF_PERF_OUTPUT(events);
"""

C_HIST = r"""
struct hk_t {
    u64 a;
    u64 b;
    u32 tgid;
    u16 seg;
    u16 slot;
};
BPF_HASH(hist, struct hk_t, u64, 262144);
"""

C_DURATION = r"""
BPF_HASH(dstart, u64, u64, 65536);
struct dk_t {
    u32 probe;
    u32 tgid;
    u32 slot;
    u32 pad;
};
BPF_HASH(dhist, struct dk_t, u64, 65536);
"""

C_KERNEL = r"""
#include <net/sock.h>
#include <linux/skbuff.h>

BPF_TABLE("lru_hash", u64, u64, kenq, 131072);
BPF_HASH(ksend, u32, u64, 65536);
BPF_HASH(rq, u32, u64, 65536);
BPF_HASH(ports, u16, u8, 1024);
BPF_HASH(pids, u32, u8, 4096);
BPF_HASH(tids, u32, u32, 65536);
struct kk_t {
    u32 kind;
    u32 key;
    u32 slot;
    u32 pad;
};
BPF_HASH(khist, struct kk_t, u64, 65536);

static __always_inline int port_ok(u16 port) {
    u32 k = 1;
    s64 *f = cfg.lookup(&k);
    if (!f || *f == 0) return 1;
    return ports.lookup(&port) != 0;
}

static __always_inline int pid_ok(u32 tgid) {
    u32 k = 2;
    s64 *f = cfg.lookup(&k);
    if (!f || *f == 0) return 1;
    return pids.lookup(&tgid) != 0;
}

/* UDP: paketin soket alma kuyruğuna girmesi -> uygulamanın okuması */
int k_udp_enq(struct pt_regs *ctx, struct sock *sk, struct sk_buff *skb) {
    u16 port = sk->__sk_common.skc_num;
    if (!port_ok(port)) return 0;
    u64 k = (u64)skb, t = bpf_ktime_get_ns();
    kenq.update(&k, &t);
    return 0;
}

int k_udp_consume(struct pt_regs *ctx, struct sock *sk, struct sk_buff *skb) {
    u64 k = (u64)skb;
    u64 *t = kenq.lookup(&k);
    if (!t) return 0;
    u64 d = bpf_ktime_get_ns() - *t;
    kenq.delete(&k);
    struct kk_t kk = {};
    kk.kind = 1;
    kk.key = sk->__sk_common.skc_num;
    kk.slot = slot_of(d);
    khist.increment(kk);
    return 0;
}

/* UDP: udp_sendmsg çağrısının süresi (gönderim yolunun çekirdek tarafı) */
int k_send_entry(struct pt_regs *ctx) {
    u64 id = bpf_get_current_pid_tgid();
    if (!pid_ok(id >> 32)) return 0;
    u32 tid = (u32)id;
    u64 t = bpf_ktime_get_ns();
    ksend.update(&tid, &t);
    return 0;
}

int k_send_return(struct pt_regs *ctx) {
    u64 id = bpf_get_current_pid_tgid();
    u32 tid = (u32)id;
    u64 *t = ksend.lookup(&tid);
    if (!t) return 0;
    u64 d = bpf_ktime_get_ns() - *t;
    ksend.delete(&tid);
    struct kk_t kk = {};
    kk.kind = 2;
    kk.key = id >> 32;
    kk.slot = slot_of(d);
    khist.increment(kk);
    return 0;
}

/* Zamanlayıcı: hedef thread'in uyanması (ya da kesilmesi) -> CPU'ya geçmesi */
TRACEPOINT_PROBE(sched, sched_wakeup) {
    u32 tid = args->pid;
    if (!tids.lookup(&tid)) return 0;
    u64 t = bpf_ktime_get_ns();
    rq.update(&tid, &t);
    return 0;
}

TRACEPOINT_PROBE(sched, sched_wakeup_new) {
    u32 tid = args->pid;
    if (!tids.lookup(&tid)) return 0;
    u64 t = bpf_ktime_get_ns();
    rq.update(&tid, &t);
    return 0;
}

TRACEPOINT_PROBE(sched, sched_switch) {
    u32 prev = args->prev_pid;
    if (args->prev_state == 0 && tids.lookup(&prev)) {
        u64 t = bpf_ktime_get_ns();
        rq.update(&prev, &t);
    }
    u32 next = args->next_pid;
    u64 *t = rq.lookup(&next);
    if (!t) return 0;
    u64 d = bpf_ktime_get_ns() - *t;
    rq.delete(&next);
    u32 *tg = tids.lookup(&next);
    struct kk_t kk = {};
    kk.kind = 3;
    kk.key = tg ? *tg : next;
    kk.slot = slot_of(d);
    khist.increment(kk);
    return 0;
}
"""

KERNEL_KINDS = {1: "udp_sockq", 2: "udp_sendmsg", 3: "runq"}


def _rd(ctype, off):
    return "({ %s _v; __builtin_memcpy(&_v, e->d + %d, sizeof(_v)); _v; })" % (ctype, off)


def gen_c(cfg, mode, sample_every=1, kernel=False):
    msg = cfg["message"]
    nb = nbytes(cfg)
    fields = msg.get("fields") or {}
    ident = cfg.get("identity") or {}
    mul = UNITS[msg.get("unit", "ns")]
    out = [C_COMMON.replace("__NB__", str(nb))]
    out.append(C_EVENTS if mode == "events" else C_HIST)
    if cfg.get("duration_probes"):
        out.append(C_DURATION)
    if kernel:
        out.append(C_KERNEL)

    for i, p in enumerate(cfg["receive_probes"]):
        path = p.get("path") or ["arg0"]
        steps = []
        for st in path[1:]:
            if st == "*":
                steps.append("    if (bpf_probe_read(&p, sizeof(p), (void *)p) != 0) { cnt(2); return 0; }")
            else:
                steps.append("    p += %d;" % int(st[1:]))
        m = msg.get("match")
        match = ""
        if m:
            match = "    if (%s != (%s)%sULL) { cnt(3); return 0; }" % (
                _rd(CTYPE[m.get("type", "u32")], m["off"]), CTYPE[m.get("type", "u32")], int(m["value"]))
        body = [
            "static __always_inline int handle_%d(struct pt_regs *ctx, u64 p) {" % i,
            "    u32 z = 0;",
            "    struct ev_t *e = scratch.lookup(&z);",
            "    if (!e) return 0;",
            "    cnt(0);",
        ] + steps + [
            "    if (p == 0) { cnt(2); return 0; }",
            "    if (bpf_probe_read(e->d, NB, (void *)p) != 0) { cnt(2); return 0; }",
            match,
            "    u64 id = bpf_get_current_pid_tgid();",
            "    e->kt = bpf_ktime_get_ns();",
            "    e->tgid = id >> 32;",
            "    e->tid = (u32)id;",
            "    e->probe = %d;" % i,
        ]
        if mode == "events":
            if sample_every > 1:
                body += [
                    "    { u32 k5 = 5; u64 *c = seen.lookup(&k5);",
                    "      if (c) { (*c)++; if ((*c) %% %d != 0) return 0; } }" % sample_every,
                ]
            body += ["    events.perf_submit(ctx, e, sizeof(*e));", "    cnt(1);"]
        else:
            def key_expr(role):
                f = ident.get(role)
                if not f or f not in fields:
                    return "0"
                fd = fields[f]
                return "(u64)" + _rd(CTYPE[fd.get("type", "u64")], fd["off"])
            body += [
                "    s64 off = 0;",
                "    { u32 k0 = 0; s64 *op = cfg.lookup(&k0); if (op) off = *op; }",
                "    u64 tp = e->kt + off;",
                "    struct hk_t hk = {};",
                "    hk.a = %s;" % key_expr("topic"),
                "    hk.b = (%s << 32) | (%s & 0xffffffff);" % (key_expr("src_node"), key_expr("writer")),
                "    hk.tgid = e->tgid;",
            ]
            tsoff = {t["name"]: t for t in msg["timestamps"]}
            for t in msg["timestamps"]:
                body.append("    u64 t_%s = (u64)%s * %dULL;" % (
                    _cid(t["name"]), _rd(CTYPE[t.get("type", "u64")], t["off"]), mul))
            for j, (_, a, b) in enumerate(hist_seg_list(cfg)):
                ea = "tp" if a == "@probe" else "t_" + _cid(a)
                eb = "tp" if b == "@probe" else "t_" + _cid(b)
                body += [
                    "    if (%s != 0 && %s != 0) {" % (ea, eb),
                    "        s64 d = (s64)(%s - %s);" % (eb, ea),
                    "        hk.seg = %d;" % j,
                    "        if (d < 0) { hk.slot = 0xFFFF; cnt(4); } else { hk.slot = slot_of((u64)d); }",
                    "        hist.increment(hk);",
                    "    }",
                ]
            body.append("    cnt(1);")
            del tsoff
        body += ["    return 0;", "}", ""]
        rk = (p.get("retval_ok") or "").replace(" ", "")
        if p.get("at", "entry") == "entry":
            body += [
                "int rx_entry_%d(struct pt_regs *ctx) {" % i,
                "    u64 p = PT_REGS_PARM%d(ctx);" % (int(path[0][3]) + 1),
                "    return handle_%d(ctx, p);" % i,
                "}",
            ]
        else:
            if path[0] != "ret":
                body += [
                    "int rx_entry_%d(struct pt_regs *ctx) {" % i,
                    "    u64 k = ((u64)(u32)bpf_get_current_pid_tgid() << 8) | %d;" % i,
                    "    u64 p = PT_REGS_PARM%d(ctx);" % (int(path[0][3]) + 1),
                    "    argp.update(&k, &p);",
                    "    return 0;",
                    "}",
                ]
            body += ["int rx_ret_%d(struct pt_regs *ctx) {" % i]
            if path[0] == "ret":
                body += ["    u64 p = PT_REGS_RC(ctx);"]
            else:
                body += [
                    "    u64 k = ((u64)(u32)bpf_get_current_pid_tgid() << 8) | %d;" % i,
                    "    u64 *pp = argp.lookup(&k);",
                    "    if (!pp) return 0;",
                    "    u64 p = *pp;",
                    "    argp.delete(&k);",
                ]
            if rk:
                op, val = re.match(r"^(>=|<=|==|!=|>|<)(-?\d+)$", rk).groups()
                body += ["    long rc = PT_REGS_RC(ctx);", "    if (!(rc %s %s)) return 0;" % (op, val)]
            body += ["    return handle_%d(ctx, p);" % i, "}"]
        out.append("\n".join(x for x in body if x != ""))

    for i, _ in enumerate(cfg.get("duration_probes") or []):
        out.append("\n".join([
            "int du_entry_%d(struct pt_regs *ctx) {" % i,
            "    u64 k = ((u64)(u32)bpf_get_current_pid_tgid() << 8) | %d;" % i,
            "    u64 t = bpf_ktime_get_ns();",
            "    dstart.update(&k, &t);",
            "    return 0;",
            "}",
            "int du_ret_%d(struct pt_regs *ctx) {" % i,
            "    u64 id = bpf_get_current_pid_tgid();",
            "    u64 k = ((u64)(u32)id << 8) | %d;" % i,
            "    u64 *t = dstart.lookup(&k);",
            "    if (!t) return 0;",
            "    u64 d = bpf_ktime_get_ns() - *t;",
            "    dstart.delete(&k);",
            "    struct dk_t dk = {};",
            "    dk.probe = %d;" % i,
            "    dk.tgid = id >> 32;",
            "    dk.slot = slot_of(d);",
            "    dhist.increment(dk);",
            "    return 0;",
            "}",
        ]))
    return "\n".join(out) + "\n"


def _cid(name):
    s = re.sub(r"[^A-Za-z0-9_]", "_", name)
    return s if not s[0].isdigit() else "_" + s


# --------------------------------------------------------------------------- kimlik
class Identity(object):
    def __init__(self, cfg):
        self.cfg = cfg
        self.node = str(cfg.get("node", socket.gethostname()))
        self.ident = cfg.get("identity") or {}
        self.names = self.ident.get("names") or {}
        self.reader_name = cfg.get("reader_app_name", "cmdline")
        self._proc = {}

    def lookup(self, field, value):
        if value is None:
            return None
        tbl = self.names.get(field) or {}
        return tbl.get(str(value))

    def proc_name(self, tgid):
        n = self._proc.get(tgid)
        if n is not None:
            return n
        n = str(tgid)
        try:
            if self.reader_name == "comm":
                with open("/proc/%d/comm" % tgid) as f:
                    n = f.read().strip()
            else:
                with open("/proc/%d/cmdline" % tgid, "rb") as f:
                    a = f.read().split(b"\0")[0].decode("utf-8", "replace")
                n = os.path.basename(a) or n
        except Exception:
            pass
        n = "%s" % n
        self._proc[tgid] = n
        return n

    def flow(self, topic_v, writer_v, src_v, tgid):
        topic = self.lookup(self.ident.get("topic"), topic_v) or ("topic-%s" % topic_v if topic_v is not None else "-")
        wapp = self.lookup(self.ident.get("writer"), writer_v) or ("writer-%s" % writer_v if writer_v is not None else "writer")
        snode = self.lookup(self.ident.get("src_node"), src_v) or (str(src_v) if src_v is not None else "?")
        rapp = self.proc_name(tgid)
        fid = "%s/%s>%s/%s#%s" % (snode, wapp, self.node, rapp, topic)
        return fid, topic, {"node": snode, "app": wapp}, {"node": self.node, "app": rapp}


# --------------------------------------------------------------------------- çıktı
class Sink(object):
    def __init__(self, out_path, send, hello):
        self.f = open(out_path, "a", buffering=1) if out_path else None
        self.q = None
        self.dropped = 0
        self.hello = hello
        if send:
            host, port = send.rsplit(":", 1)
            self.addr = (host, int(port))
            self.q = queue.Queue(maxsize=200000)
            t = threading.Thread(target=self._sender, name="sender")
            t.daemon = True
            t.start()
        self.write(hello)

    def write(self, rec):
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        if self.f:
            self.f.write(line + "\n")
        if self.q is not None:
            try:
                self.q.put_nowait(line)
            except queue.Full:
                self.dropped += 1

    def _sender(self):
        s = None
        while True:
            try:
                if s is None:
                    s = socket.create_connection(self.addr, timeout=5)
                    s.settimeout(None)
                    s.sendall((json.dumps(self.hello, ensure_ascii=False) + "\n").encode("utf-8"))
                lines = [self.q.get()]
                try:
                    while len(lines) < 2000:
                        lines.append(self.q.get_nowait())
                except queue.Empty:
                    pass
                s.sendall(("\n".join(lines) + "\n").encode("utf-8"))
            except Exception as ex:
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
                s = None
                sys.stderr.write("latprobe: toplayıcıya bağlanılamadı (%s), 2 sn sonra yeniden\n" % ex)
                time.sleep(2)


# --------------------------------------------------------------------------- olay çözümleme
class Decoder(object):
    def __init__(self, cfg, ident):
        self.cfg = cfg
        self.ident = ident
        msg = cfg["message"]
        self.mul = UNITS[msg.get("unit", "ns")]
        self.realtime = msg.get("clock", "realtime") == "realtime"
        self.fields = msg.get("fields") or {}
        self.tss = msg["timestamps"]
        self.segs = cfg["_segs"]
        self.ui = cfg.get("ui") or {}
        idn = cfg.get("identity") or {}
        self.roles = {r: idn.get(r) for r in ("topic", "writer", "src_node", "seq")}
        self.off = 0

    def _f(self, d, fd):
        fmt, _ = TYPES[fd.get("type", "u64")]
        return struct.unpack_from(fmt, d, fd["off"])[0]

    def decode(self, d, kt, tgid):
        ts = {}
        for t in self.tss:
            v = self._f(d, t)
            if v:
                ts[t["name"]] = v * self.mul
        ts["@probe"] = kt + (self.off if self.realtime else 0)
        vals = {}
        for role, fname in self.roles.items():
            if fname and fname in self.fields:
                vals[role] = self._f(d, self.fields[fname])
        fid, topic, fr, to = self.ident.flow(vals.get("topic"), vals.get("writer"), vals.get("src_node"), tgid)
        seg = {}
        for name, a, b in self.segs:
            if a in ts and b in ts:
                seg[name] = round((ts[b] - ts[a]) / 1e6, 6)
        rec = {"t": ts["@probe"], "flow": fid, "topic": topic, "from": fr, "to": to, "seg": seg}
        if "seq" in vals:
            rec["seq"] = vals["seq"]
        names = self.cfg["_tsnames"]
        first = next((ts[n] for n in names if n in ts), None)
        if first is not None:
            rec["e2e"] = round((ts["@probe"] - first) / 1e6, 6)
        for k in ("pub", "transfer", "deliver"):
            if k in self.ui:
                a, b = self.ui[k]
                if a in ts and b in ts:
                    rec[k] = round((ts[b] - ts[a]) / 1e6, 6)
        if not all(k in rec for k in ("pub", "transfer", "deliver")):
            for k in ("pub", "transfer", "deliver"):
                rec.pop(k, None)
        return rec


# --------------------------------------------------------------------------- süreç eşleme
def find_tids(spec):
    """spec: {"pids":[..], "comm":["mwt_sub", ...]} -> {tid: tgid}"""
    want_pids = set(int(p) for p in (spec.get("pids") or []))
    comms = spec.get("comm") or []
    out = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        pid = int(d)
        ok = pid in want_pids
        if not ok and comms:
            try:
                with open("/proc/%d/comm" % pid) as f:
                    c = f.read().strip()
                ok = any(c.startswith(x[:15]) for x in comms)
            except Exception:
                continue
        if not ok:
            continue
        try:
            for t in os.listdir("/proc/%d/task" % pid):
                out[int(t)] = pid
        except Exception:
            pass
    return out


# --------------------------------------------------------------------------- ana akış
def main():
    ap = argparse.ArgumentParser(description="eBPF ile gömülü timestamp tabanlı segment gecikmesi ölçümü")
    ap.add_argument("-c", "--config", required=True)
    ap.add_argument("--mode", choices=("events", "hist"), default="events")
    ap.add_argument("--sample-every", type=int, default=1, help="events modunda her N. mesajı gönder")
    ap.add_argument("--kernel", action="store_true", help="UDP soket kuyruğu, udp_sendmsg ve runq problarını da aç")
    ap.add_argument("--out", help="JSONL çıktı dosyası (ekler)")
    ap.add_argument("--send", help="host:port, lat-serve toplayıcısına gönder")
    ap.add_argument("--interval", type=float, default=1.0, help="durum/histogram aralığı (sn)")
    ap.add_argument("--duration", type=float, default=0, help="bu kadar saniye sonra çık")
    ap.add_argument("--pid", type=int, default=-1, help="uprobe'ları yalnızca bu sürece bağla")
    ap.add_argument("--dry-run", action="store_true", help="üretilen BPF C kodunu yaz ve çık")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    try:
        cfg = load_config(a.config)
    except (ConfigError, ValueError, OSError) as ex:
        sys.exit("yapılandırma hatası: %s" % ex)
    text = gen_c(cfg, a.mode, max(1, a.sample_every), a.kernel)
    if a.dry_run:
        sys.stdout.write(text)
        return
    if os.geteuid() != 0:
        sys.exit("root olarak çalıştırın (sudo)")
    try:
        from bcc import BPF
    except ImportError:
        sys.exit("python3-bcc bulunamadı: offline/install-offline.sh ile kurun")

    try:
        b = BPF(text=text)
    except Exception as ex:
        sys.exit("BPF derlenemedi/yüklenemedi: %s\n(--dry-run ile kodu görün; çekirdek başlıkları için kernel-devel-$(uname -r) gerekli)" % ex)

    attached = []
    for i, p in enumerate(cfg["receive_probes"]):
        path = p.get("path") or ["arg0"]
        try:
            if p.get("at", "entry") == "entry":
                b.attach_uprobe(name=p["binary"], sym=p["symbol"], fn_name="rx_entry_%d" % i, pid=a.pid)
            else:
                if path[0] != "ret":
                    b.attach_uprobe(name=p["binary"], sym=p["symbol"], fn_name="rx_entry_%d" % i, pid=a.pid)
                b.attach_uretprobe(name=p["binary"], sym=p["symbol"], fn_name="rx_ret_%d" % i, pid=a.pid)
            attached.append("uprobe %s:%s (%s)" % (p["binary"], p["symbol"], p.get("at", "entry")))
        except Exception as ex:
            sys.exit("%s:%s bağlanamadı: %s\n(probe/find-symbols.sh ile sembolü kontrol edin)" % (p["binary"], p["symbol"], ex))
    dprobes = cfg.get("duration_probes") or []
    for i, p in enumerate(dprobes):
        try:
            b.attach_uprobe(name=p["binary"], sym=p["symbol"], fn_name="du_entry_%d" % i, pid=a.pid)
            b.attach_uretprobe(name=p["binary"], sym=p["symbol"], fn_name="du_ret_%d" % i, pid=a.pid)
            attached.append("süre %s:%s" % (p["binary"], p["symbol"]))
        except Exception as ex:
            sys.stderr.write("UYARI: süre probu %s bağlanamadı: %s\n" % (p.get("name"), ex))

    kcfg = cfg.get("kernel") or {}
    if a.kernel:
        for ev, fn in (("__udp_enqueue_schedule_skb", "k_udp_enq"), ("skb_consume_udp", "k_udp_consume")):
            try:
                b.attach_kprobe(event=ev, fn_name=fn)
                attached.append("kprobe " + ev)
            except Exception as ex:
                sys.stderr.write("UYARI: kprobe %s bağlanamadı (%s); soket kuyruğu ölçülmeyecek\n" % (ev, ex))
        try:
            b.attach_kprobe(event="udp_sendmsg", fn_name="k_send_entry")
            b.attach_kretprobe(event="udp_sendmsg", fn_name="k_send_return")
            attached.append("kprobe udp_sendmsg")
        except Exception as ex:
            sys.stderr.write("UYARI: udp_sendmsg bağlanamadı: %s\n" % ex)
        ports = kcfg.get("udp_ports") or []
        if ports:
            for pt in ports:
                b["ports"][ct.c_ushort(int(pt))] = ct.c_ubyte(1)
            b["cfg"][ct.c_int(1)] = ct.c_longlong(1)
        spids = (kcfg.get("send_pids") or {})
        if spids.get("pids") or spids.get("comm"):
            b["cfg"][ct.c_int(2)] = ct.c_longlong(1)
        attached.append("tracepoint sched_wakeup/sched_switch")

    ident = Identity(cfg)
    dec = Decoder(cfg, ident)
    hello = {"kind": "hello", "node": ident.node, "node_name": cfg.get("node_name", ident.node),
             "mode": a.mode, "version": VERSION, "host": socket.gethostname(),
             "segments": [s[0] for s in cfg["_segs"]], "t": clock_ns(CLOCK_REALTIME)}
    sink = Sink(a.out, a.send, hello)

    def set_off():
        o = rt_minus_mono()
        dec.off = o
        b["cfg"][ct.c_int(0)] = ct.c_longlong(o)
    set_off()

    stats = {"ev": 0, "lost": 0}
    nb = nbytes(cfg)

    class Ev(ct.Structure):
        _fields_ = [("kt", ct.c_uint64), ("tgid", ct.c_uint32), ("tid", ct.c_uint32),
                    ("probe", ct.c_uint32), ("pad", ct.c_uint32), ("d", ct.c_uint8 * nb)]

    if a.mode == "events":
        def on_ev(cpu, data, size):
            e = ct.cast(data, ct.POINTER(Ev)).contents
            try:
                rec = dec.decode(bytes(bytearray(e.d)), e.kt, e.tgid)
            except Exception:
                return
            stats["ev"] += 1
            sink.write(rec)

        def on_lost(n):
            stats["lost"] += n
        b["events"].open_perf_buffer(on_ev, page_cnt=256, lost_cb=on_lost)

    stop = {"v": False}

    def _sig(*_):
        stop["v"] = True
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    if not a.quiet:
        sys.stderr.write("latprobe %s: %s modu, düğüm %s\n  %s\n" % (VERSION, a.mode, ident.node, "\n  ".join(attached)))

    prev_hist, prev_d, prev_k = {}, {}, {}
    seg_names = [s[0] for s in hist_seg_list(cfg)]
    sched_spec = kcfg.get("sched") or {}
    send_spec = kcfg.get("send_pids") or {}
    t0 = time.time()
    next_tick = t0 + a.interval
    next_procs = 0
    chrony = None

    def counters():
        seen = b["seen"]
        return [seen.sum(ct.c_int(i)).value for i in range(8)]

    def delta(tbl, prev):
        cur, out = {}, {}
        for k, v in tbl.items():
            key = tuple(getattr(k, f[0]) for f in k._fields_)
            cur[key] = v.value
            dv = v.value - prev.get(key, 0)
            if dv > 0:
                out[key] = dv
        return cur, out

    while not stop["v"]:
        if a.mode == "events":
            b.perf_buffer_poll(timeout=100)
        else:
            time.sleep(0.1)
        now = time.time()
        if a.kernel and now >= next_procs:
            next_procs = now + 2
            if sched_spec:
                tids = find_tids(sched_spec)
                tm = b["tids"]
                tm.clear()
                for tid, tg in tids.items():
                    tm[ct.c_uint(tid)] = ct.c_uint(tg)
            if send_spec.get("pids") or send_spec.get("comm"):
                pm = b["pids"]
                pm.clear()
                for tg in set(find_tids(send_spec).values()):
                    pm[ct.c_uint(tg)] = ct.c_ubyte(1)
        if now < next_tick:
            if a.duration and now - t0 >= a.duration:
                break
            continue
        next_tick += a.interval
        set_off()
        tnow = clock_ns(CLOCK_REALTIME)

        if a.mode == "hist":
            prev_hist, dh = delta(b["hist"], prev_hist)
            groups = {}
            for (ka, kb, tgid, seg, slot), c in dh.items():
                groups.setdefault((ka, kb, tgid), []).append((seg, slot, c))
            for (ka, kb, tgid), items in groups.items():
                src = (kb >> 32) if (cfg.get("identity") or {}).get("src_node") else None
                wr = (kb & 0xffffffff) if (cfg.get("identity") or {}).get("writer") else None
                tp = ka if (cfg.get("identity") or {}).get("topic") else None
                fid, topic, fr, to = ident.flow(tp, wr, src, tgid)
                rec = {"kind": "hist", "t": tnow, "flow": fid, "topic": topic, "from": fr, "to": to,
                       "hist": {}, "seg": {}, "neg": {}}
                for seg, slot, c in items:
                    name = seg_names[seg]
                    if slot == NEG_SLOT:
                        rec["neg"][name.lstrip("@")] = rec["neg"].get(name.lstrip("@"), 0) + c
                        continue
                    pair = [round(slot_mid_ms(slot), 6), c]
                    if name.startswith("@"):
                        rec["hist"].setdefault(name[1:], []).append(pair)
                    else:
                        rec["seg"].setdefault(name, []).append(pair)
                if not all(k in rec["hist"] for k in ("pub", "transfer", "deliver")):
                    for k in ("pub", "transfer", "deliver"):
                        rec["hist"].pop(k, None)
                if not rec["neg"]:
                    del rec["neg"]
                stats["ev"] += sum(c for s, sl, c in items if seg_names[s] == "@e2e")
                sink.write(rec)

        krecs = []
        if dprobes:
            prev_d, dd = delta(b["dhist"], prev_d)
            agg = {}
            for (probe, tgid, slot, _), c in dd.items():
                agg.setdefault((probe, tgid), []).append([round(slot_mid_ms(slot), 6), c])
            for (probe, tgid), h in agg.items():
                krecs.append({"kind": "kernel", "t": tnow, "node": ident.node, "metric": "uprobe:" + dprobes[probe]["name"],
                              "key": ident.proc_name(tgid), "hist": h})
        if a.kernel:
            prev_k, dk = delta(b["khist"], prev_k)
            agg = {}
            for (kind, key, slot, _), c in dk.items():
                agg.setdefault((kind, key), []).append([round(slot_mid_ms(slot), 6), c])
            for (kind, key), h in agg.items():
                label = ("port %d" % key) if kind == 1 else ident.proc_name(key)
                krecs.append({"kind": "kernel", "t": tnow, "node": ident.node, "metric": KERNEL_KINDS[kind], "key": label, "hist": h})
        for r in krecs:
            sink.write(r)

        if int(now - t0) % 10 < a.interval:
            chrony = chrony_offset_us()
        cs = counters()
        if not a.quiet:
            line = "[%s] olay %d/sn  okuma hatası %d  eşleşmeyen %d  negatif segment %d  kayıp %d  saat ofseti %s" % (
                time.strftime("%H:%M:%S"), stats["ev"] / a.interval, cs[2], cs[3], cs[4], stats["lost"],
                ("%.1f µs" % chrony) if chrony is not None else "chrony yok")
            if sink.dropped:
                line += "  gönderilemeyen %d" % sink.dropped
            sys.stderr.write(line + "\n")
            for r in krecs:
                pc, n = hist_pcts([(v, c) for v, c in r["hist"]])
                if n:
                    sys.stderr.write("    %-22s %-18s n=%-7d p50 %8.3f  p99 %8.3f  p99.9 %8.3f ms\n" % (
                        r["metric"], str(r["key"])[:18], n, pc.get(.5, 0), pc.get(.99, 0), pc.get(.999, 0)))
        stats["ev"] = 0
        if a.duration and now - t0 >= a.duration:
            break


if __name__ == "__main__":
    main()
