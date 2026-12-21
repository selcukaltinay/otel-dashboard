#!/usr/bin/env bash
# Airgapped düğümde kurulum. İki kaynaktan birini kullanır:
#
#   A) make-bundle.sh arşivi:
#        sudo ./install-offline.sh /path/latkit-bundle
#   B) RHEL 8.5 kurulum DVD'si (yalnızca çekirdek GA sürümündeyse: 4.18.0-348.el8):
#        sudo ./install-offline.sh --iso /path/rhel-8.5-x86_64-dvd.iso
#
# Seçenekler:
#   --prefix /opt/latkit   araç setinin kurulacağı yer (varsayılan)
#   --no-repo              createrepo meta verisi yoksa RPM'leri doğrudan kur
#   --no-gpg               imza denetimini kapat (önerilmez)
set -euo pipefail
PREFIX=/opt/latkit
SRC=""; ISO=""; NOREPO=0; GPG=1
while [ $# -gt 0 ]; do
  case "$1" in
    --iso) ISO="$2"; shift 2;;
    --prefix) PREFIX="$2"; shift 2;;
    --no-repo) NOREPO=1; shift;;
    --no-gpg) GPG=0; shift;;
    -h|--help) sed -n '2,14p' "$0"; exit 0;;
    *) SRC="$1"; shift;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "root olarak çalıştırın"; exit 1; }
KVER="$(uname -r)"
KBASE="${KVER%.x86_64}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PKGS="bcc-tools python3-bcc bpftrace binutils kernel-devel-$KBASE"
REPOFILE=/etc/yum.repos.d/latkit-local.repo
GPGKEY=/etc/pki/rpm-gpg/RPM-GPG-KEY-redhat-release
GPGLINE="gpgcheck=1
gpgkey=file://$GPGKEY"
[ "$GPG" = 1 ] || GPGLINE="gpgcheck=0"

if [ -n "$ISO" ]; then
  MNT=/mnt/rhel-iso
  mkdir -p "$MNT"
  mountpoint -q "$MNT" || mount -o loop,ro "$ISO" "$MNT"
  cat > "$REPOFILE" <<EOF
[latkit-iso-baseos]
name=RHEL ISO BaseOS
baseurl=file://$MNT/BaseOS
$GPGLINE
[latkit-iso-appstream]
name=RHEL ISO AppStream
baseurl=file://$MNT/AppStream
$GPGLINE
EOF
  if ! dnf -q --disablerepo='*' --enablerepo='latkit-iso-*' list --available "kernel-devel-$KBASE" >/dev/null 2>&1 \
     && ! rpm -q "kernel-devel-$KBASE" >/dev/null; then
    echo "UYARI: ISO'da kernel-devel-$KBASE yok. Çekirdeğiniz GA sürümünden farklı."
    echo "       Bağlı bir makinede: ./offline/make-bundle.sh $KVER  ile paket hazırlayın."
    PKGS="${PKGS/kernel-devel-$KBASE/}"
  fi
  dnf -y --disablerepo='*' --enablerepo='latkit-iso-*' install $PKGS
else
  [ -n "$SRC" ] || { echo "kaynak dizin ya da --iso verin"; exit 2; }
  SRC="$(cd "$SRC" && pwd)"
  [ -d "$SRC/rpms" ] || { echo "$SRC/rpms bulunamadı"; exit 2; }
  if [ -f "$SRC/KERNELS" ] && ! grep -q "^${KBASE}\(\.x86_64\)\?$" "$SRC/KERNELS"; then
    echo "UYARI: arşiv şu çekirdekler için hazırlanmış: $(tr '\n' ' ' < "$SRC/KERNELS")"
    echo "       bu düğüm: $KVER. kernel-devel eşleşmeyebilir."
  fi
  if [ -f "$SRC/RPM-GPG-KEY-redhat-release" ] && [ ! -f "$GPGKEY" ]; then cp "$SRC/RPM-GPG-KEY-redhat-release" "$GPGKEY"; fi
  if [ "$NOREPO" = 1 ] || [ ! -d "$SRC/rpms/repodata" ]; then
    echo "repodata yok; gereken RPM'ler doğrudan kuruluyor"
    cd "$SRC/rpms"
    dnf -y --disablerepo='*' install ./bcc-[0-9]*.rpm ./bcc-tools-*.rpm ./python3-bcc-*.rpm ./bpftrace-*.rpm \
        ./kernel-devel-"$KVER".rpm 2>/dev/null || dnf -y --disablerepo='*' install ./*.rpm
  else
    cat > "$REPOFILE" <<EOF
[latkit-local]
name=latkit yerel depo
baseurl=file://$SRC/rpms
$GPGLINE
EOF
    dnf -y --disablerepo='*' --enablerepo=latkit-local install $PKGS
  fi
fi

echo "== Araç seti $PREFIX"
mkdir -p "$PREFIX"
if [ -n "$SRC" ] && [ -d "$SRC/kit" ]; then cp -a "$SRC/kit/." "$PREFIX/"; else cp -a "$HERE/." "$PREFIX/"; fi
chmod +x "$PREFIX"/probe/*.py "$PREFIX"/probe/*.sh "$PREFIX"/offline/*.sh "$PREFIX"/server/*.py 2>/dev/null || true

if ! mountpoint -q /sys/kernel/debug; then mount -t debugfs none /sys/kernel/debug || true; fi

echo
"$PREFIX/offline/check-env.sh" || true
echo
echo "Kurulum tamam. Doğrulama:  cd $PREFIX && make -C selftest && sudo ./selftest/run.sh"
