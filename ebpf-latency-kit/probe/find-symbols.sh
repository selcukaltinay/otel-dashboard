#!/usr/bin/env bash
# Bir paylaşımlı kütüphanede uprobe bağlanabilecek fonksiyonları listeler.
#   ./probe/find-symbols.sh /opt/mw/lib/libmw.so [desen]
# Örnek:  ./probe/find-symbols.sh /opt/mw/lib/libreader.so 'take|read|recv|on_data'
set -eu
LIB="${1:?kullanım: $0 <kütüphane.so> [desen]}"
PAT="${2:-take|read|recv|receive|deliver|dispatch|on_data|write|publish|send}"

echo "== $LIB"
file -L "$LIB" 2>/dev/null || true
if readelf -S "$LIB" 2>/dev/null | grep -q '\.symtab'; then echo "statik sembol tablosu: var"; else echo "statik sembol tablosu: yok (yalnızca dışa açık semboller probe'lanabilir)"; fi
readelf -n "$LIB" 2>/dev/null | awk '/Build ID/{print "build-id: "$3}'

echo
echo "== Desene uyan tanımlı fonksiyonlar ($PAT)"
echo "   uprobe 'symbol' alanına SOL sütundaki adı yazın (C++ için mangled ad)."
{ nm -D --defined-only "$LIB" 2>/dev/null; nm --defined-only "$LIB" 2>/dev/null; } \
  | awk '$2 ~ /^[TtWw]$/ {print $3}' | sort -u \
  | while read -r s; do
      d="$(echo "$s" | c++filt)"
      if echo "$d" | grep -Eiq "$PAT"; then printf '%-60s %s\n' "$s" "$d"; fi
    done

echo
echo "== USDT probları (varsa)"
readelf -n "$LIB" 2>/dev/null | awk '/stapsdt/{f=1} f&&/Name:/{print "  "$2} f&&/Provider:/{printf "  %s:", $2}' || true

cat <<'TXT'

Sonraki adım: fonksiyonun gerçekten mesaj başına çağrıldığını doğrulayın:
  sudo bpftrace -e 'uprobe:LIB:SEMBOL { @[comm] = count(); } interval:s:2 { print(@); clear(@); }'
Argümanın gösterdiği belleği döküp timestamp ofsetlerini bulmak için:
  sudo ./probe/peek.py LIB SEMBOL --path arg1 --at return --bytes 128
TXT
