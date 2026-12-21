# eBPF gecikme ölçüm araç seti (airgapped RHEL 8.5)

DDS benzeri, yerel yazıcı ve okuyucu brokerlı bir sistemde mesajların hangi aşamada ne kadar beklediğini eBPF ile ölçer. Uygulama kodunda değişiklik gerekmez.

```
 DataWriter ──► yazıcı broker ──UDP──► okuyucu broker ──► DataReader
 app_write      wb_in   wb_out          rb_in   rb_out     @probe
     └─ app→yazıcı ─┘└ işleme ┘└── ağ ──┘└ işleme ┘└ okuyucu→uygulama ┘
```

## Nasıl ölçer

1. **Gömülü timestamp'ler (ana ölçüm).** Okuyucu kütüphanede mesajı uygulamaya veren fonksiyona (örneğin `take`) bir uprobe bağlanır. Mesaj başlığındaki ara timestamp'ler o anda bellekten okunur. Son nokta olan `@probe` eBPF'in kendi saatiyle alınır. Tüm segmentler tek bir yerde, mesaj başına hesaplanır. Yazıcı tarafına prob bağlamak ya da mesajları düğümler arasında eşleştirmek gerekmez.
2. **Çekirdek probları (`--kernel`).** Timestamp'lerin göremediği gecikmeleri ölçer:
   - **UDP soket kuyruğu:** paketin soket kuyruğuna girmesinden uygulamanın okumasına kadar, port başına (`__udp_enqueue_schedule_skb` → `skb_consume_udp`).
   - **udp_sendmsg süresi:** gönderen süreç başına.
   - **Çalıştırma kuyruğu bekleme:** okuyucu thread'in uyanmasından CPU'ya geçmesine kadar (`sched_wakeup` → `sched_switch`).
3. **Fonksiyon süreleri (`duration_probes`).** Seçilen kütüphane fonksiyonlarının giriş-çıkış süresi, örneğin `write` çağrısının uygulamayı ne kadar beklettiği.

İki çalışma modu var:

| Mod | Ne yapar | Ne zaman |
|---|---|---|
| `events` | Her mesaj (`--sample-every N` ile her N.) kullanıcı alanına gelir. Kesin yüzdelikler, mesaj başına kayıt. | Saniyede onbinlerce mesaja kadar, ayrıntılı inceleme |
| `hist` | Segmentler çekirdekte hesaplanır ve log histogramlara yazılır, saniyede bir okunur. Çözünürlük yaklaşık %19. | Yüksek hız, uzun süreli izleme |

## Dizin yapısı

| Yol | İçerik |
|---|---|
| `offline/make-bundle.sh` | İnternete bağlı RHEL 8'de RPM'leri ve araç setini tek arşivde toplar |
| `offline/install-offline.sh` | Airgapped düğümde arşivden ya da RHEL 8.5 ISO'sundan kurulum |
| `offline/check-env.sh` | Çekirdek, kernel-devel, BCC, saat senkronu ve sembol kontrolü |
| `probe/latprobe.py` | Ana toplayıcı (BCC, python3.6) |
| `probe/peek.py` | Fonksiyon argümanının belleğini döker, timestamp ofsetlerini bulur |
| `probe/find-symbols.sh` | Kütüphanedeki prob bağlanabilecek fonksiyonları listeler |
| `probe/config.example.json` | Kendi kütüphaneniz için şablon |
| `selftest/` | Aynı yapıda küçük bir UDP yazıcı/okuyucu ve uçtan uca doğrulama (`run.sh`) |
| `server/lat-serve.py` | Düğümlerden veri toplar, arayüzü sunar (yalnızca stdlib) |
| `server/latreport.py` | Segment/akış/çekirdek özeti ve önce-sonra karşılaştırması |
| `server/fake-feed.py` | Arayüzü gerçek veri olmadan denemek için sahte veri üretir |
| `ui/index.html` | Gecikme haritası (dış bağlantı yok) |
| `docs/MODEL_PROMPT.md` | Yerel modelin kurulumu ve config doldurmayı yönetmesi için sistem promptu |

Kurulumu ve yer tutucuların doldurulmasını içerideki bir modelle adım adım yürütmek isterseniz: [docs/MODEL_PROMPT.md](docs/MODEL_PROMPT.md).

## 1. Paketleri airgapped ortama taşıma

Gerekenler: `bcc`, `bcc-tools`, `python3-bcc`, `bpftrace`, `binutils` ve **çalışan çekirdekle birebir aynı sürümde** `kernel-devel`. BCC programları düğümde derlediği için kernel-devel zorunludur.

**Yol A: ISO.** Düğümler RHEL 8.5 GA çekirdeğindeyse (`uname -r` = `4.18.0-348.el8.x86_64`) her şey kurulum DVD'sinde var:

```bash
sudo ./offline/install-offline.sh --iso /path/rhel-8.5-x86_64-dvd.iso
```

**Yol B: paket arşivi.** Çekirdek güncellenmişse ISO'daki kernel-devel uymaz. Bağlı ve abonelikli bir RHEL 8 makinesinde:

```bash
# hedef düğümlerdeki `uname -r` değerlerini verin
RELEASEVER=8.5 ./offline/make-bundle.sh 4.18.0-348.7.1.el8_5.x86_64
# latkit-bundle-YYYYMMDD.tar.gz ve .sha256 dosyasını medya ile taşıyın
```

Airgapped düğümde:

```bash
sha256sum -c latkit-bundle-*.tar.gz.sha256
tar xzf latkit-bundle-*.tar.gz
sudo ./latkit-bundle/kit/offline/install-offline.sh ./latkit-bundle   # /opt/latkit'e kurar
```

Betik yerel bir dnf deposu tanımlar ve yalnızca gereken paketleri Red Hat imza denetimiyle kurar. Sonunda `check-env.sh` çalışır.

## 2. Kurulumu doğrulama (selftest)

Kendi kütüphanenize geçmeden önce araç zincirinin o düğümde çalıştığını görün:

```bash
cd /opt/latkit
sudo ./selftest/run.sh 20 5000 events
sudo ./selftest/run.sh 20 5000 hist
```

`mwt_sub` kendi ölçtüğü uçtan uca gecikmeyi yazar. latprobe'un raporladığı `e2e` değeri buna yakın olmalı. Ölçüm noktaları birkaç µs farklı olduğu için birebir aynı çıkmaz.

## 3. Kendi kütüphanenize uyarlama

**a) Mesaj başına çağrılan okuma fonksiyonunu bulun.**

```bash
./probe/find-symbols.sh /opt/mw/lib/libmw_reader.so 'take|read|on_data'
sudo bpftrace -e 'uprobe:/opt/mw/lib/libmw_reader.so:SEMBOL { @[comm] = count(); } interval:s:2 { print(@); clear(@); }'
```

Sayaç, mesaj hızıyla aynı oranda artmalı. C++ fonksiyonları için sol sütundaki mangled adı kullanın.

**b) Mesaj düzenini ve ofsetleri çıkarın.**

```bash
sudo ./probe/peek.py /opt/mw/lib/libmw_reader.so SEMBOL --path arg1 --at return --bytes 128
```

`peek`, şu ana yakın CLOCK_REALTIME değerlerini ofset ve birim (ns/µs/ms) ile işaretler. Örnekler arasında birer artan alanları da sıra numarası adayı olarak gösterir. Mesaj argümanın kendisinde değilse yolu değiştirin:

| Fonksiyon imzası | `path` | `at` |
|---|---|---|
| `int take(R*, Msg* out)`, mesaj dönüşte dolu | `["arg1"]` | `return` |
| `int take(R*, Msg** out)` | `["arg1", "*"]` | `return` |
| `void on_data(const Msg* m)` | `["arg0"]` | `entry` |
| `Msg* next(R*)` | `["ret"]` | `return` |
| Başlık yapının 16. baytındaki işaretçide | `["arg0", "+16", "*"]` | `entry` |

`retval_ok: ">0"` yalnızca fonksiyon başarılı döndüğünde ölçer.

**c) `probe/config.example.json`'ı kopyalayıp doldurun.** Doldurulacak yerler:

- `message.timestamps`: alan adları, ofsetler, tipler. `unit` birimi (ns/us/ms), `clock` saat türü (realtime/monotonic).
- `segments`: `[ad, başlangıç, bitiş]` biçiminde. `@probe` okuma anını gösterir.
- `ui`: arayüzün üç bandına (yayın/aktarım/teslim) hangi aralıkların düşeceği.
- `identity`: akışı tanımlayan alanlar (topic, writer, kaynak düğüm) ve okunur adlar. Okuyucu uygulama adı süreçten otomatik alınır.
- `match` (isteğe bağlı): başlıkta sabit bir magic değeri varsa diğer çağrıları eler.

Kontrol: `sudo ./offline/check-env.sh config.json` ve `./probe/latprobe.py -c config.json --dry-run`.

## 4. Çalıştırma

Toplayıcı makinede:

```bash
./server/lat-serve.py --save /var/tmp/latkit-$(date +%F).jsonl    # http://<sunucu>:8080/
```

Her düğümde:

```bash
sudo ./probe/latprobe.py -c /etc/latkit/config.json --mode hist --kernel --send <sunucu>:7700
# ya da yalnızca kayıt:
sudo ./probe/latprobe.py -c /etc/latkit/config.json --out /var/tmp/run1.jsonl --duration 120
```

Konsolda saniyede bir şu durum satırı çıkar: olay hızı, okuma hatası, eşleşmeyen mesaj, negatif segment, perf kaybı ve chrony sapması. Bunlardan biri sıfırdan büyükse önce onu çözün:

- **okuma hatası:** `path` ya da ofset yanlış.
- **eşleşmeyen:** `match` değeri tutmuyor.
- **kayıp:** events modunda kullanıcı alanı yetişemiyor. `--sample-every` ya da `--mode hist` kullanın.

Arayüzü gerçek veri olmadan denemek için `./server/fake-feed.py --send 127.0.0.1:7700`.

## 5. Optimizasyon döngüsü

```bash
sudo ./probe/latprobe.py -c config.json --kernel --out once.jsonl --duration 300
#   ... değişikliği uygula (CPU izolasyonu, IRQ affinity, soket tamponu, polling, broker ayarı)
sudo ./probe/latprobe.py -c config.json --kernel --out sonra.jsonl --duration 300
./server/latreport.py once.jsonl --compare sonra.jsonl
```

Hangi ölçüm neye işaret eder:

| Gözlem | Olası neden ve bakılacak yer |
|---|---|
| `ağ` p99 yüksek, `UDP soket kuyruğu` düşük | NIC/switch, kesme birleştirme (`ethtool -c`), IRQ'ların CPU dağılımı |
| `UDP soket kuyruğu` p99 yüksek | Okuyucu broker paketi geç okuyor: thread önceliği, `Çalıştırma kuyruğu`, `SO_RCVBUF` |
| `Çalıştırma kuyruğu` p99 yüksek | CPU çekişmesi: `isolcpus`/`taskset`, `chrt -f`, tuned `latency-performance` profili |
| `okuyucu işleme`/`yazıcı işleme` kuyruğu uzun | Broker içi kilit, kopyalama, toplu işleme ayarları. `duration_probes` ile ilgili fonksiyonu ölçün |
| `okuyucu→uygulama` yüksek | Uygulamanın `take` çağırma sıklığı, dinleyici thread'inin uyanması |

Ek araçlar (bcc-tools): `/usr/share/bcc/tools/runqlat -p PID`, `offcputime -p PID`, `softirqs`, `hardirqs`.

## Saat senkronu ve doğruluk

- Aynı düğümdeki segmentler (yazıcı içi, okuyucu içi, `okuyucu→uygulama`) senkrondan bağımsızdır.
- Düğümler arası segment (`ağ` ve onu içeren `transfer`/`e2e`) iki saatin farkını da içerir. chrony ile LAN'da bu fark genellikle onlarca µs mertebesindedir. latprobe her 10 sn'de `chronyc tracking` sapmasını yazar. Negatif segment sayacı saatlerin ayrıştığını gösterir.
- Alt-µs doğruluk gerekiyorsa `linuxptp` (ISO'da var) ile PTP kullanın. `check-env.sh`, NIC'lerin donanım zaman damgası desteğini raporlar.
- `@probe`, `bpf_ktime_get_ns()` (monotonic) ile alınır. latprobe bunu saniyede bir ölçtüğü REALTIME−MONOTONIC farkıyla gerçek saate çevirir.

## Bilinen sınırlar

- Bu araç seti BPF yüklemeye izin vermeyen bir ortamda geliştirildi. Üretilen tüm BPF programları BCC ile derlendi. Kullanıcı alanı kodu, gerçek trafikle ve Python 3.6 uyumluluk denetimiyle test edildi. Çekirdek doğrulayıcısı (verifier) ise ilk kez sizin RHEL 8.5 çekirdeğinizde çalışacak: ilk iş `selftest/run.sh`'ı çalıştırın. Hata çıkarsa `--dry-run` çıktısı ve hata mesajı sorunu bulmaya yeter.
- Okunacak başlık en fazla 512 bayt. Timestamp'ler sabit ofsetlerde olmalı. Değişken uzunluklu serileştirmede, başlığa işaret eden bir `path` gerekir.
- events modunda Python'un işleyebileceği olay hızı sınırlıdır (çekirdek başına yaklaşık 50–100 bin/sn). Daha yüksek hızlarda `hist` kullanın.
- Kernel probu adları 4.18 içindir. Başka çekirdeklerde fonksiyon satır içine alınmışsa bağlanamaz. latprobe bunu uyarıyla bildirip devam eder.
- latprobe root olarak çalışır (CAP_SYS_ADMIN). Üretimde süreyi `--duration` ile sınırlayın.
