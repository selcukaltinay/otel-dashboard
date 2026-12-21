#!/usr/bin/env bash
# İnternete bağlı (abonelikli) bir RHEL 8 makinesinde çalıştırın. Airgapped düğümlere
# taşınacak tek bir arşiv üretir: RPM'ler + yerel depo meta verisi + bu araç seti.
#
#   ./offline/make-bundle.sh <hedef_uname_r> [<hedef_uname_r> ...]
#   örn: ./offline/make-bundle.sh 4.18.0-348.el8.x86_64
#
# Hedef düğümlerde `uname -r` çıktısını buraya verin. kernel-devel sürümü çalışan
# çekirdekle BİREBİR aynı olmalı; aksi halde BCC derleyemez.
#
# Ortam değişkenleri:
#   RELEASEVER=8.5        dnf --releasever (hedefle aynı alt sürüm)
#   EXTRA_PKGS="..."      eklenecek başka paketler
#   WITH_BUILD=1          selftest derlemek için gcc/make de eklensin (varsayılan 1)
set -euo pipefail
[ $# -ge 1 ] || { sed -n '2,13p' "$0"; exit 2; }

HERE="$(cd "$(dirname "$0")/.." && pwd)"
RELEASEVER="${RELEASEVER:-8.5}"
WITH_BUILD="${WITH_BUILD:-1}"
OUT="${OUT:-$PWD/latkit-bundle}"
STAMP="$(date +%Y%m%d)"

PKGS="bcc bcc-tools python3-bcc bpftrace binutils elfutils chrony ethtool linuxptp python3 file"
for k in "$@"; do
  base="${k%.x86_64}"
  PKGS="$PKGS kernel-devel-$base kernel-headers-$base"
done
[ "$WITH_BUILD" = 1 ] && PKGS="$PKGS gcc make glibc-devel"
PKGS="$PKGS ${EXTRA_PKGS:-}"

command -v dnf >/dev/null || { echo "dnf yok: bu betik RHEL 8 üzerinde çalışmalı"; exit 1; }
rm -rf "$OUT" && mkdir -p "$OUT/rpms"

echo "== Paketler indiriliyor (releasever=$RELEASEVER)"
echo "   $PKGS"
# --alldeps: hedefte zaten kurulu olsa bile bağımlılık kapanışının tamamını indir.
# Hedefte yalnızca gereken paketler kurulur (install-offline.sh), fazlası depoda bekler.
dnf download --releasever="$RELEASEVER" --resolve --alldeps --arch=x86_64,noarch \
    --destdir "$OUT/rpms" $PKGS

echo "== Yerel depo meta verisi"
if command -v createrepo_c >/dev/null; then
  createrepo_c -q "$OUT/rpms"
else
  echo "   createrepo_c yok; 'dnf install createrepo_c' ile kurun ya da hedefte install-offline.sh --no-repo kullanın"
fi

echo "== Araç seti kopyalanıyor"
mkdir -p "$OUT/kit"
( cd "$HERE" && tar --exclude='./selftest/*.so' --exclude='./selftest/mwt_pub' --exclude='./selftest/mwt_sub' \
    --exclude='*.jsonl' --exclude='__pycache__' -cf - . ) | tar -C "$OUT/kit" -xf -
cp /etc/pki/rpm-gpg/RPM-GPG-KEY-redhat-release "$OUT/" 2>/dev/null || true
printf '%s\n' "$@" > "$OUT/KERNELS"

ARCHIVE="latkit-bundle-$STAMP.tar.gz"
tar -C "$(dirname "$OUT")" -czf "$ARCHIVE" "$(basename "$OUT")"
sha256sum "$ARCHIVE" | tee "$ARCHIVE.sha256"
echo
echo "Hazır: $ARCHIVE  ($(du -h "$ARCHIVE" | cut -f1))"
echo "Hedefte:  tar xzf $ARCHIVE && sudo ./latkit-bundle/kit/offline/install-offline.sh ./latkit-bundle"
