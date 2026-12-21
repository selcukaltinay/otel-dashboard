#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
latreport: latprobe JSONL kayıtlarını özetler; iki ölçümü karşılaştırır.

  ./server/latreport.py run1.jsonl
  ./server/latreport.py once.jsonl --compare sonra.jsonl
  ./server/latreport.py run.jsonl --flows 20 --json ozet.json

Tüm süreler µs. events kayıtları için yüzdelikler kesin, hist kayıtları için
log kovalardan (~%19 çözünürlük) hesaplanır.
"""
from __future__ import print_function

import argparse
import json
import sys

PS = (0.5, 0.9, 0.99, 0.999)


class Acc(object):
    """Ağırlıklı değer toplayıcı (ms cinsinden girer, µs cinsinden raporlar)"""
    __slots__ = ("vals", "neg", "mn", "mx")

    def __init__(self):
        self.vals = {}
        self.neg = 0
        self.mn = None
        self.mx = None

    def add(self, ms, c=1):
        if ms < 0:
            self.neg += c
        v = round(ms * 1000.0, 3)
        self.vals[v] = self.vals.get(v, 0) + c
        self.mn = v if self.mn is None or v < self.mn else self.mn
        self.mx = v if self.mx is None or v > self.mx else self.mx

    def stats(self):
        items = sorted(self.vals.items())
        n = sum(c for _, c in items)
        out = {"n": n, "max": self.mx, "min": self.mn, "neg": self.neg}
        if not n:
            return out
        acc, j = 0, 0
        for v, c in items:
            acc += c
            while j < len(PS) and acc >= PS[j] * n:
                out["p%g" % (PS[j] * 100)] = v
                j += 1
        out["mean"] = sum(v * c for v, c in items) / n
        return out


def load(paths):
    seg, ui, flows, kern, hello = {}, {}, {}, {}, []
    bad = 0
    order = []
    for path in paths:
        with open(path, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    bad += 1
                    continue
                k = r.get("kind")
                if k == "hello":
                    hello.append(r)
                    for s in r.get("segments") or []:
                        if s not in order:
                            order.append(s)
                elif k == "kernel":
                    key = (r.get("node", "?"), r.get("metric"), str(r.get("key")))
                    a = kern.setdefault(key, Acc())
                    for v, c in r.get("hist") or []:
                        a.add(v, c)
                elif k == "hist":
                    for name, pairs in (r.get("seg") or {}).items():
                        a = seg.setdefault(name, Acc())
                        for v, c in pairs:
                            a.add(v, c)
                    for name, pairs in (r.get("hist") or {}).items():
                        a = ui.setdefault(name, Acc())
                        for v, c in pairs:
                            a.add(v, c)
                    for name, c in (r.get("neg") or {}).items():
                        seg.setdefault(name, Acc()).neg += c
                    fa = flows.setdefault(r.get("flow"), [r, Acc()])
                    for v, c in (r.get("hist") or {}).get("e2e") or []:
                        fa[1].add(v, c)
                elif "flow" in r:
                    for name, v in (r.get("seg") or {}).items():
                        seg.setdefault(name, Acc()).add(v)
                    for name in ("e2e", "pub", "transfer", "deliver"):
                        if name in r:
                            ui.setdefault(name, Acc()).add(r[name])
                    if "e2e" in r:
                        flows.setdefault(r["flow"], [r, Acc()])[1].add(r["e2e"])
    return {"seg": seg, "ui": ui, "flows": flows, "kern": kern, "hello": hello, "bad": bad, "order": order}


def fmt(v):
    if v is None:
        return "-"
    if abs(v) >= 1000:
        return "%.0f" % v
    if abs(v) >= 100:
        return "%.1f" % v
    return "%.2f" % v


COLS = ("n", "p50", "p90", "p99", "p99.9", "max")


def row(label, st, width=28):
    cells = [str(st.get("n", 0))] + [fmt(st.get(c)) for c in COLS[1:]]
    extra = "  negatif %d" % st["neg"] if st.get("neg") else ""
    return ("  %-" + str(width) + "s %9s %9s %9s %9s %9s %9s%s") % ((label[:width],) + tuple(cells) + (extra,))


def head(title, width=28):
    print("\n" + title)
    print(("  %-" + str(width) + "s %9s %9s %9s %9s %9s %9s") % (("",) + COLS))


def pct_change(a, b):
    if a in (None, 0) or b is None:
        return "-"
    return "%+.0f%%" % ((b - a) / a * 100)


def main():
    ap = argparse.ArgumentParser(description="latprobe JSONL özeti (µs)")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--compare", nargs="+", help="karşılaştırılacak ikinci ölçüm")
    ap.add_argument("--flows", type=int, default=10, help="en kötü N akışı listele")
    ap.add_argument("--json", help="özeti JSON olarak da yaz")
    a = ap.parse_args()

    A = load(a.files)
    if A["bad"]:
        print("uyarı: %d satır okunamadı" % A["bad"], file=sys.stderr)
    nodes = sorted(set((h.get("node"), h.get("mode")) for h in A["hello"]))
    print("Kayıt: %s   düğüm/mod: %s" % (", ".join(a.files), ", ".join("%s/%s" % x for x in nodes) or "-"))

    def seg_names(D):
        names = list(D["order"]) + [k for k in D["seg"] if k not in D["order"]]
        return [n for n in names if n in D["seg"]]

    summary = {"segments": {}, "ui": {}, "kernel": {}, "flows": {}}
    if not a.compare:
        head("Segmentler (µs)")
        for name in seg_names(A):
            st = A["seg"][name].stats()
            summary["segments"][name] = st
            print(row(name, st))
        head("Uçtan uca ve UI eşlemesi (µs)")
        for name in ("pub", "transfer", "deliver", "e2e"):
            if name in A["ui"]:
                st = A["ui"][name].stats()
                summary["ui"][name] = st
                print(row(name, st))
        if A["kern"]:
            head("Çekirdek ve fonksiyon süreleri (µs)", 40)
            for key in sorted(A["kern"]):
                st = A["kern"][key].stats()
                summary["kernel"]["%s|%s|%s" % key] = st
                print(row("%s %s @%s" % (key[1], key[2], key[0]), st, 40))
        if A["flows"] and a.flows:
            head("p99'a göre en kötü %d akış, uçtan uca (µs)" % a.flows, 52)
            fl = [(fid, rec, acc.stats()) for fid, (rec, acc) in A["flows"].items()]
            fl.sort(key=lambda x: -(x[2].get("p99") or 0))
            for fid, rec, st in fl[:a.flows]:
                lbl = "%s@%s → %s@%s %s" % (rec["from"]["app"], rec["from"]["node"], rec["to"]["app"], rec["to"]["node"], rec.get("topic", ""))
                summary["flows"][fid] = st
                print(row(lbl, st, 52))
        neg = sum(A["seg"][n].neg for n in A["seg"])
        if neg:
            print("\nNot: %d negatif segment değeri var. Düğümler arası segmentlerde bu, saat farkını gösterir; "
                  "chrony sapması bu değerlerin hata payıdır." % neg)
    else:
        B = load(a.compare)
        print("Karşılaştırma: %s" % ", ".join(a.compare))
        print("\n  %-26s %24s %24s %24s" % ("µs", "p50  önce → sonra", "p99  önce → sonra", "p99.9  önce → sonra"))

        def cmp_line(label, sa, sb):
            cells = []
            for c in ("p50", "p99", "p99.9"):
                cells.append("%7s → %-7s %6s" % (fmt(sa.get(c)), fmt(sb.get(c)), pct_change(sa.get(c), sb.get(c))))
            print("  %-26s %24s %24s %24s" % ((label[:26],) + tuple(cells)))
        names = seg_names(A) + [n for n in seg_names(B) if n not in A["seg"]]
        for n in names:
            cmp_line(n, A["seg"].get(n, Acc()).stats(), B["seg"].get(n, Acc()).stats())
        for n in ("e2e",):
            if n in A["ui"] or n in B["ui"]:
                cmp_line("uçtan uca", A["ui"].get(n, Acc()).stats(), B["ui"].get(n, Acc()).stats())
        for key in sorted(set(A["kern"]) | set(B["kern"])):
            cmp_line("%s %s" % (key[1], key[2]), A["kern"].get(key, Acc()).stats(), B["kern"].get(key, Acc()).stats())
    if a.json:
        with open(a.json, "w") as f:
            json.dump(summary, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
