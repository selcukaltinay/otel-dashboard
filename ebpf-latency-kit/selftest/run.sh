#!/usr/bin/env bash
# Araç setini kendi kütüphanenize bağlamadan önce uçtan uca doğrular.
#   sudo ./selftest/run.sh [süre_sn=20] [msj/sn=5000] [mod=events|hist]
# mwt_sub'ın kendi ölçtüğü uçtan uca gecikme ile latprobe'un bulduğu "e2e" yakın olmalı.
set -euo pipefail
cd "$(dirname "$0")/.."
DUR="${1:-20}"; RATE="${2:-5000}"; MODE="${3:-events}"
[ "$(id -u)" = 0 ] || { echo "root olarak çalıştırın"; exit 1; }
make -s -C selftest
LIB="$(pwd)/selftest/libmwtest.so"
CFG="$(mktemp /tmp/latkit-cfg.XXXX.json)"
OUT="/tmp/latkit-selftest-$MODE.jsonl"
SUBLOG="/tmp/latkit-sub.log"
sed "s#./selftest/libmwtest.so#$LIB#g" selftest/config.selftest.json > "$CFG"
rm -f "$OUT"

./selftest/mwt_sub 7400 $((DUR + 4)) > "$SUBLOG" &
SUB=$!
sleep 0.5
python3 probe/latprobe.py -c "$CFG" --mode "$MODE" --kernel --out "$OUT" --duration "$DUR" &
LP=$!
sleep 4
echo "== yayın: $RATE msj/sn, $((DUR - 6)) sn"
./selftest/mwt_pub 127.0.0.1 7400 1 7 2 "$RATE" $((DUR - 6))
wait "$LP" || true
wait "$SUB" || true

echo
python3 server/latreport.py "$OUT"
echo "== mwt_sub'ın kendi ölçümü (karşılaştırma için doğru cevap)"
cat "$SUBLOG"
rm -f "$CFG"
echo
echo "Kayıt: $OUT   (UI'da görmek için: python3 server/lat-serve.py --replay $OUT)"
