#!/usr/bin/env bash
# Hedef düğümde eBPF ölçümü için ön koşulları denetler. Değişiklik yapmaz.
#   sudo ./offline/check-env.sh [config.json]
set -u
CFG="${1:-}"
ok()   { printf '  \033[32mOK\033[0m    %s\n' "$*"; }
warn() { printf '  \033[33mUYARI\033[0m %s\n' "$*"; WARN=$((WARN+1)); }
bad()  { printf '  \033[31mHATA\033[0m  %s\n' "$*"; FAIL=$((FAIL+1)); }
WARN=0; FAIL=0
KVER="$(uname -r)"

echo "== Sistem"
if [ -r /etc/redhat-release ]; then ok "$(cat /etc/redhat-release)"; else warn "/etc/redhat-release yok (RHEL dışı sistem?)"; fi
ok "çekirdek $KVER"
[ "$(id -u)" = "0" ] || warn "root değilsiniz; bazı denetimler eksik kalabilir"

echo "== Çekirdek yetenekleri"
KCONF="/boot/config-$KVER"
if [ -r "$KCONF" ]; then
  for o in CONFIG_BPF_SYSCALL CONFIG_UPROBE_EVENTS CONFIG_KPROBE_EVENTS CONFIG_BPF_EVENTS CONFIG_DEBUG_INFO_BTF; do
    if grep -q "^$o=y" "$KCONF"; then ok "$o=y"; else
      if [ "$o" = CONFIG_DEBUG_INFO_BTF ]; then warn "$o yok (BCC için gerekmez, bpftrace BTF kullanamaz)"; else bad "$o etkin değil"; fi
    fi
  done
else
  warn "$KCONF okunamadı"
fi
[ -e /sys/kernel/btf/vmlinux ] && ok "BTF: /sys/kernel/btf/vmlinux" || warn "BTF yok"
if [ -d /sys/kernel/tracing ] && [ -e /sys/kernel/tracing/uprobe_events ]; then ok "tracefs /sys/kernel/tracing"
elif [ -e /sys/kernel/debug/tracing/uprobe_events ]; then ok "tracefs /sys/kernel/debug/tracing"
else warn "tracefs bağlı değil:  mount -t debugfs none /sys/kernel/debug"; fi
if [ -r /sys/kernel/security/lockdown ]; then
  L="$(cat /sys/kernel/security/lockdown)"
  case "$L" in *"[none]"*) ok "lockdown: none";; *) warn "lockdown: $L (Secure Boot açıksa kprobe/bpf kısıtlanabilir)";; esac
fi
P="$(cat /proc/sys/kernel/perf_event_paranoid 2>/dev/null || echo ?)"; ok "perf_event_paranoid=$P (root için sorun değil)"
command -v getenforce >/dev/null && ok "SELinux: $(getenforce)"
ML="$(ulimit -l)"; [ "$ML" = "unlimited" ] && ok "memlock unlimited" || warn "memlock $ML KB; latprobe root olarak çalışınca BCC bunu kendisi yükseltir. Hata görürseniz: ulimit -l unlimited"

echo "== Araçlar"
if [ -d "/lib/modules/$KVER/build/include" ]; then ok "kernel-devel-$KVER kurulu (BCC derlemesi için gerekli)"
else bad "kernel-devel-$KVER yok: /lib/modules/$KVER/build eksik. Paket sürümü uname -r ile birebir aynı olmalı"; fi
if python3 -c 'import bcc' 2>/dev/null; then ok "python3-bcc $(rpm -q --qf '%{VERSION}' python3-bcc 2>/dev/null)"; else bad "python3-bcc yok"; fi
command -v bpftrace >/dev/null && ok "bpftrace $(bpftrace --version 2>/dev/null)" || warn "bpftrace yok (isteğe bağlı)"
[ -d /usr/share/bcc/tools ] && ok "bcc-tools /usr/share/bcc/tools" || warn "bcc-tools yok (isteğe bağlı: runqlat, offcputime...)"
command -v nm >/dev/null && ok "binutils (nm/readelf)" || warn "binutils yok: find-symbols.sh çalışmaz"

echo "== Saat senkronu"
if command -v chronyc >/dev/null; then
  T="$(chronyc -c tracking 2>/dev/null)"
  if [ -n "$T" ]; then
    OFF="$(echo "$T" | cut -d, -f5)"; RMS="$(echo "$T" | cut -d, -f7)"
    ok "chrony: anlık sapma ${OFF}s, rms ${RMS}s (düğümler arası segmentlerin hata payı bu mertebede)"
  else warn "chronyd çalışmıyor"; fi
else warn "chronyc yok"; fi
if command -v ethtool >/dev/null; then
  for IF in $(ls /sys/class/net | grep -v '^lo$'); do
    if ethtool -T "$IF" 2>/dev/null | grep -q hardware-transmit; then ok "$IF donanım zaman damgası destekliyor (PTP ile alt-µs senkron mümkün)"
    elif ethtool -T "$IF" 2>/dev/null | grep -q software-transmit; then ok "$IF yazılım zaman damgası (PTP yazılım modu ~birkaç µs)"; fi
  done
fi

if [ -n "$CFG" ]; then
  echo "== Yapılandırmadaki semboller ($CFG)"
  python3 - "$CFG" <<'PY'
import json, subprocess, sys
cfg = json.load(open(sys.argv[1]))
for p in (cfg.get("receive_probes") or []) + (cfg.get("duration_probes") or []):
    b, s = p.get("binary"), p.get("symbol")
    try:
        out = subprocess.check_output(["nm", "-D", "--defined-only", b], stderr=subprocess.STDOUT).decode()
        hit = any(l.split()[-1] == s for l in out.splitlines() if l.strip())
        if not hit:
            out2 = subprocess.check_output(["nm", "--defined-only", b], stderr=subprocess.DEVNULL).decode()
            hit = any(l.split()[-1] == s for l in out2.splitlines() if l.strip())
        print(("  \033[32mOK\033[0m    " if hit else "  \033[31mHATA\033[0m  ") + "%s: %s" % (b, s) + ("" if hit else " bulunamadı (C++ ise mangled adı yazın: find-symbols.sh)"))
    except Exception as e:
        print("  \033[31mHATA\033[0m  %s okunamadı: %s" % (b, e))
PY
fi

echo
echo "Sonuç: $FAIL hata, $WARN uyarı"
[ "$FAIL" = 0 ]
