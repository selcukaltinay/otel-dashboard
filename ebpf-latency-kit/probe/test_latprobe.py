#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BCC gerektirmeyen birim testleri:  python3 probe/test_latprobe.py"""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import latprobe as lp  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, "..", "selftest", "config.selftest.json")


def c_slot(d):
    """BPF tarafındaki flog2/slot_of'un satır satır kopyası"""
    if d < 4:
        return d
    v, r = d, 0
    for sh in (32, 16, 8, 4, 2):
        if v >> sh:
            v >>= sh
            r += sh
    if v >> 1:
        r += 1
    return r * 4 + ((d >> (r - 2)) & 3)


class T(unittest.TestCase):
    def setUp(self):
        self.cfg = lp.load_config(CFG)

    def test_slot_parity_and_bounds(self):
        for d in list(range(0, 300)) + [10 ** k + j for k in range(3, 12) for j in (-1, 0, 1, 7)]:
            s = lp.slot_of(d)
            self.assertEqual(s, c_slot(d))
            lo, hi = lp.slot_bounds(s)
            self.assertTrue(lo <= d < hi, (d, s, lo, hi))

    def test_nbytes(self):
        self.assertEqual(lp.nbytes(self.cfg), 64)

    def test_decode(self):
        base = 1700000000 * 10 ** 9
        ts = [base, base + 3000, base + 10000, base + 60000, base + 61000]
        d = struct.pack("<IIIIQ5Q", 0x4B54414C, 1, 7, 2, 42, *ts)
        dec = lp.Decoder(self.cfg, lp.Identity(self.cfg))
        dec.off = 1000
        kt = base + 71000 - 1000  # @probe = kt + off
        r = dec.decode(d, kt, os.getpid())
        self.assertEqual(r["topic"], "Track/State")
        self.assertEqual(r["from"], {"node": "n2", "app": "radar-01"})
        self.assertEqual(r["to"]["node"], "n1")
        self.assertEqual(r["seq"], 42)
        self.assertAlmostEqual(r["seg"]["ağ"], 0.05)
        self.assertAlmostEqual(r["seg"]["take→uygulama"], 0.01)
        self.assertAlmostEqual(r["e2e"], 0.071)
        self.assertAlmostEqual(r["pub"] + r["transfer"] + r["deliver"], r["e2e"])

    def test_hist_pcts(self):
        pc, n = lp.hist_pcts([(1.0, 98), (10.0, 1), (100.0, 1)])
        self.assertEqual(n, 100)
        self.assertEqual(pc[0.5], 1.0)
        self.assertEqual(pc[0.99], 10.0)
        self.assertEqual(pc[0.999], 100.0)

    def test_gen_c_modes(self):
        for mode in ("events", "hist"):
            src = lp.gen_c(self.cfg, mode, 4, True)
            self.assertIn("rx_ret_0", src)
            self.assertIn("du_ret_0", src)
            self.assertIn("k_udp_enq", src)
        self.assertIn("perf_submit", lp.gen_c(self.cfg, "events"))
        self.assertIn("hist.increment", lp.gen_c(self.cfg, "hist"))

    def test_bad_config(self):
        import json
        import tempfile
        bad = dict(self.cfg)
        bad = json.loads(json.dumps({k: v for k, v in self.cfg.items() if not k.startswith("_")}))
        bad["segments"] = [["x", "yok", "@probe"]]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(bad, f)
        with self.assertRaises(lp.ConfigError):
            lp.load_config(f.name)
        os.unlink(f.name)

    def test_rt_offset_sane(self):
        o = lp.rt_minus_mono()
        self.assertGreater(o, 10 ** 18)


if __name__ == "__main__":
    unittest.main(verbosity=1)
