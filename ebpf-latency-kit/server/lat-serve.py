#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lat-serve: düğümlerdeki latprobe'lardan JSONL toplar, arayüzü ve canlı akışı sunar.
Yalnızca Python standart kütüphanesi (RHEL 8 python3.6) kullanır.

  ./server/lat-serve.py                               # TCP 7700 alım, HTTP 8080
  ./server/lat-serve.py --save tum.jsonl              # gelen her şeyi diske de yaz
  ./server/lat-serve.py --replay run1.jsonl --speed 1 # kaydı UI'da yeniden oynat

Tarayıcı: http://<sunucu>:8080/
Düğümlerde: sudo ./probe/latprobe.py -c config.json --send <sunucu>:7700
"""
from __future__ import print_function

import argparse
import collections
import json
import os
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))


class Store(object):
    def __init__(self, maxlen, save):
        self.lock = threading.Lock()
        self.buf = collections.deque(maxlen=maxlen)
        self.next = 0
        self.flows = {}
        self.nodes = {}
        self.save = open(save, "a", buffering=1) if save else None
        self.rx = 0
        self.peers = {}

    def add(self, rec, peer=None):
        with self.lock:
            k = rec.get("kind")
            if k == "hello":
                n = rec.get("node")
                if n:
                    self.nodes[n] = rec.get("node_name") or n
                if peer:
                    self.peers[peer] = {"node": n, "since": time.time(), "mode": rec.get("mode")}
            elif "flow" in rec and rec.get("from") and rec.get("to"):
                fid = rec["flow"]
                if fid not in self.flows:
                    self.flows[fid] = {"id": fid, "topic": rec.get("topic", "-"), "from": rec["from"], "to": rec["to"]}
                    for e in (rec["from"], rec["to"]):
                        self.nodes.setdefault(e.get("node"), e.get("node"))
            self.buf.append((self.next, rec))
            self.next += 1
            self.rx += 1
            if self.save:
                self.save.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")

    def since(self, i, mx):
        with self.lock:
            if not self.buf:
                return self.next, [], False
            first = self.buf[0][0]
            reset = i < first
            start = max(i, first) - first
            out = [r for _, r in list(self.buf)[start:start + mx]]
            return first + start + len(out), out, reset

    def topology(self):
        with self.lock:
            return {"nodes": [{"id": k, "name": v} for k, v in sorted(self.nodes.items(), key=lambda x: str(x[0]))],
                    "flows": list(self.flows.values())}


STORE = None
UI_PATH = None


class Ingest(socketserver.StreamRequestHandler):
    def handle(self):
        peer = "%s:%d" % self.client_address
        sys.stderr.write("lat-serve: %s bağlandı\n" % peer)
        for raw in self.rfile:
            raw = raw.strip()
            if not raw:
                continue
            try:
                STORE.add(json.loads(raw.decode("utf-8")), peer)
            except ValueError:
                continue
        sys.stderr.write("lat-serve: %s ayrıldı\n" % peer)
        with STORE.lock:
            STORE.peers.pop(peer, None)


class TCPIngest(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


class Web(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj):
        self._send(200, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            with open(UI_PATH, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/topology":
            return self._json(STORE.topology())
        if u.path == "/api/samples":
            q = parse_qs(u.query)
            i = int((q.get("since") or ["0"])[0])
            mx = min(50000, int((q.get("max") or ["20000"])[0]))
            nxt, out, reset = STORE.since(i, mx)
            return self._json({"next": nxt, "samples": out, "reset": reset})
        if u.path == "/api/status":
            with STORE.lock:
                return self._json({"received": STORE.rx, "flows": len(STORE.flows), "nodes": STORE.nodes, "peers": STORE.peers})
        self._send(404, b"not found", "text/plain")


class HTTPThreaded(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def replay(paths, speed, loop):
    while True:
        prev_t, prev_wall = None, None
        for p in paths:
            with open(p) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    t = r.get("t")
                    if speed > 0 and t:
                        if prev_t is not None:
                            wait = (t - prev_t) / 1e9 / speed - (time.time() - prev_wall)
                            if wait > 0:
                                time.sleep(min(wait, 5))
                        prev_t, prev_wall = t, time.time()
                    STORE.add(r, "replay")
        sys.stderr.write("lat-serve: yeniden oynatma bitti\n")
        if not loop:
            return


def hostport(s, default_host="0.0.0.0"):
    if ":" in s:
        h, p = s.rsplit(":", 1)
        return h or default_host, int(p)
    return default_host, int(s)


def main():
    global STORE, UI_PATH
    ap = argparse.ArgumentParser(description="latprobe toplayıcısı ve arayüz sunucusu")
    ap.add_argument("--listen", default="0.0.0.0:7700", help="latprobe --send için TCP adresi")
    ap.add_argument("--http", default="0.0.0.0:8080", help="arayüz adresi")
    ap.add_argument("--ui", default=os.path.join(HERE, "..", "ui", "index.html"))
    ap.add_argument("--save", help="gelen kayıtları bu JSONL dosyasına ekle")
    ap.add_argument("--replay", nargs="+", help="JSONL kayıtlarını oynat")
    ap.add_argument("--speed", type=float, default=1.0, help="replay hızı (0 = beklemeden)")
    ap.add_argument("--loop", action="store_true", help="replay'i sürekli tekrarla")
    ap.add_argument("--buffer", type=int, default=300000, help="bellekte tutulacak kayıt sayısı")
    a = ap.parse_args()

    UI_PATH = os.path.abspath(a.ui)
    if not os.path.exists(UI_PATH):
        sys.exit("arayüz bulunamadı: %s" % UI_PATH)
    STORE = Store(a.buffer, a.save)

    if a.replay:
        t = threading.Thread(target=replay, args=(a.replay, a.speed, a.loop))
        t.daemon = True
        t.start()
    else:
        ing = TCPIngest(hostport(a.listen), Ingest)
        t = threading.Thread(target=ing.serve_forever)
        t.daemon = True
        t.start()
        sys.stderr.write("lat-serve: latprobe alımı tcp://%s:%d\n" % hostport(a.listen))

    web = HTTPThreaded(hostport(a.http), Web)
    sys.stderr.write("lat-serve: arayüz http://%s:%d/\n" % hostport(a.http))
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
