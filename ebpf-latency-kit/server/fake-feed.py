#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fake-feed: latprobe çıktısını taklit eden sahte veri üretir. Arayüzü ve lat-serve'ü gerçek
ölçüm olmadan denemek içindir. Ürettiği kayıtlar latprobe'un --mode hist --kernel çıktısıyla
aynı biçimdedir.

  ./server/lat-serve.py &
  ./server/fake-feed.py --nodes 4 --apps 120 --send 127.0.0.1:7700
  ./server/fake-feed.py --out ornek.jsonl --duration 30         # dosyaya yaz
"""
from __future__ import print_function

import argparse
import json
import math
import os
import random
import socket
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "probe"))
from latprobe import slot_mid_ms, slot_of  # noqa: E402

PRE = ["radar", "iz", "harita", "c2", "telem", "kayit", "alarm", "sensor", "fuzyon", "gui", "nav", "link"]
TOP = ["Track/State", "Radar/Plot", "Nav/Pose", "Health/Heartbeat", "C2/Command", "Sensor/Raw", "Alarm/Event"]


def lognorm(mu_us, sigma):
    return mu_us * math.exp(sigma * random.gauss(0, 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", type=int, default=4)
    ap.add_argument("--apps", type=int, default=120, help="düğüm başına uygulama")
    ap.add_argument("--rate", type=int, default=60, help="akış başına saniyelik örnek")
    ap.add_argument("--send")
    ap.add_argument("--out")
    ap.add_argument("--duration", type=float, default=0)
    a = ap.parse_args()

    random.seed(7)
    nodes = ["n%d" % (i + 1) for i in range(a.nodes)]
    apps = {n: ["%s-%03d" % (random.choice(PRE), j + 1) for j in range(a.apps)] for n in nodes}
    flows = []
    for i, n in enumerate(nodes):
        for w in apps[n]:
            if random.random() > 0.5:
                continue
            for _ in range(random.randint(1, 2)):
                m = n if random.random() < 0.35 else random.choice(nodes)
                r = random.choice(apps[m])
                flows.append({"src": n, "w": w, "dst": m, "r": r, "topic": random.choice(TOP),
                              "net": 8 if n == m else 45 + 20 * abs(nodes.index(m) - i),
                              "tail": 0.04 if random.random() < 0.04 else 0.006})
    sys.stderr.write("fake-feed: %d düğüm, %d akış\n" % (len(nodes), len(flows)))

    fout = open(a.out, "w") if a.out else None
    state = {"sock": None}

    def emit(recs):
        data = "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in recs)
        if fout:
            fout.write(data)
        if a.send:
            try:
                if state["sock"] is None:
                    h, p = a.send.rsplit(":", 1)
                    state["sock"] = socket.create_connection((h, int(p)))
                state["sock"].sendall(data.encode("utf-8"))
            except Exception as ex:
                sys.stderr.write("fake-feed: gönderilemedi (%s)\n" % ex)
                state["sock"] = None
                time.sleep(1)

    emit([{"kind": "hello", "node": n, "node_name": "Düğüm %d" % (i + 1), "mode": "hist", "t": int(time.time() * 1e9),
           "segments": ["app→yazıcı", "yazıcı işleme", "ağ", "okuyucu kuyruk", "take→uygulama"]} for i, n in enumerate(nodes)])

    t0 = time.time()
    while True:
        tick = time.time()
        tn = int(tick * 1e9)
        recs = []
        for f in flows:
            segs = {k: {} for k in ("app→yazıcı", "yazıcı işleme", "ağ", "okuyucu kuyruk", "take→uygulama")}
            ui = {k: {} for k in ("pub", "transfer", "deliver", "e2e")}
            for _ in range(a.rate):
                s1 = lognorm(4, .35)
                s2 = lognorm(6, .3)
                net = lognorm(f["net"], .2)
                s4 = lognorm(5, .4)
                s5 = lognorm(3, .5)
                u = random.random()
                if u < f["tail"]:
                    net *= random.uniform(4, 15)
                elif u < f["tail"] * 1.3:
                    s4 *= random.uniform(20, 80)
                vals = (s1, s2, net, s4, s5)
                for k, v in zip(segs, vals):
                    sl = slot_of(int(v * 1000))
                    segs[k][sl] = segs[k].get(sl, 0) + 1
                for k, v in (("pub", s1 + s2), ("transfer", net), ("deliver", s4 + s5), ("e2e", sum(vals))):
                    sl = slot_of(int(v * 1000))
                    ui[k][sl] = ui[k].get(sl, 0) + 1
            conv = lambda h: [[round(slot_mid_ms(s), 6), c] for s, c in sorted(h.items())]
            recs.append({"kind": "hist", "t": tn, "flow": "%s/%s>%s/%s#%s" % (f["src"], f["w"], f["dst"], f["r"], f["topic"]),
                         "topic": f["topic"], "from": {"node": f["src"], "app": f["w"]}, "to": {"node": f["dst"], "app": f["r"]},
                         "hist": {k: conv(v) for k, v in ui.items()}, "seg": {k: conv(v) for k, v in segs.items()}})
        for n in nodes:
            for metric, key, mu, sg in (("udp_sockq", "port 7400", 9, .6), ("runq", "okuyucu", 6, .9), ("udp_sendmsg", "yazici", 7, .3)):
                h = {}
                for _ in range(400):
                    v = lognorm(mu, sg) * (random.uniform(10, 40) if random.random() < 0.005 else 1)
                    sl = slot_of(int(v * 1000))
                    h[sl] = h.get(sl, 0) + 1
                recs.append({"kind": "kernel", "t": tn, "node": n, "metric": metric, "key": key,
                             "hist": [[round(slot_mid_ms(s), 6), c] for s, c in sorted(h.items())]})
        emit(recs)
        if a.duration and tick - t0 >= a.duration:
            break
        time.sleep(max(0, 1 - (time.time() - tick)))


if __name__ == "__main__":
    main()
