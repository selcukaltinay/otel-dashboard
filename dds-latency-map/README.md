# DDS gecikme haritası

DDS benzeri, yerel brokerlı bir yayın-abone topolojisi için interaktif kuyruk gecikmesi (tail latency) arayüzü. Her düğümde biri yazma, biri okuma için iki ayrı broker vardır:

DataWriter → yazıcı broker → (ağ) → okuyucu broker → DataReader

## Çalıştırma

`index.html` dosyasını tarayıcıda açın. Kurulum ya da derleme gerekmez. Sayfa ilk açılışta örnek veriyle çalışır.

## Özellikler

- p50 / p90 / p99 / p99.9 / en yüksek değer: akış, bağlantı ve sistem düzeyinde, yaklaşık 15 sn kayan pencere
- Logaritmik gecikme histogramı, segment kırılımı (yayın / aktarım / teslim) ve kuyruğa en çok katkı veren segment
- Düğüm başına yüzlerce uygulama için sağlık halkası, aranabilir uygulama listesi, sıralanabilir akış tablosu
- Parçacıklar gerçek dağılımdan örneklenen gecikmeyle akar, kuyruktaki mesajlar görünür şekilde geride kalır

## Veri besleme

```js
LatencyUI.setTopology({
  nodes: [{ id: "n1", name: "Düğüm 1" }, { id: "n2", name: "Düğüm 2" }],
  flows: [{ id: "f1", topic: "Track/State",
            from: { node: "n1", app: "radar-01" },
            to:   { node: "n2", app: "c2-04" }, rate: 120 }]
});

LatencyUI.push([
  { flow: "f1", pub: 0.21, transfer: 3.9, deliver: 0.34 },   // segmentli örnek (ms)
  { flow: "f1", e2e: 4.6 },                                   // yalnızca uçtan uca
  { flow: "f1", values: [4.1, 4.3, 18.2] }                    // toplu örnek
]);

// WebSocket ile
const ws = new WebSocket("wss://sunucunuz/latency");
ws.onmessage = e => LatencyUI.push(JSON.parse(e.data));
```

JSON'u sayfaya yapıştırabilir ya da dosya olarak sürükleyebilirsiniz. postMessage ile `{type: "latency:topology" | "latency:samples", data}` göndermek de desteklenir.

Notlar: Yüzdelikler logaritmik histogramdan (dekad başına 16 kova, yaklaşık %15 çözünürlük) hesaplanır. Akış başına p99.9 için pencerede en az 1000 örnek gerekir.
