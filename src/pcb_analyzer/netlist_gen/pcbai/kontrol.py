"""Board JSON kontrol katmanı — analizi entegre özelliklerine göre denetler.

Analiz çoğu yerde net ADINA dayanır: adında ``RS422`` geçen bir net UART
arayüzüne, ``VCC_X`` adlı bir net güç ağacına girer. Ad yanıltıcıysa (net hiçbir
alıcı-verici entegresine gitmiyorsa, "rail" hiçbir entegreyi beslemiyorsa)
analiz boş/yanlış bloklar taşır. Bu katman board JSON'unu IC bilgi
veritabanıyla (anahtar: BOM üretici parça numarası) karşılaştırır ve:

* **malzeme bilgisi** — parçanın pin adı/tipi/elektriksel/bağlantı bilgisini,
  kullanım amacını, teknik özelliklerini veritabanı kaydıyla denetler; eksikleri
  doldurur, çelişkileri bildirir (kılıf farkı şüphesinde DOKUNMAZ);
* **arayüzler** — bir arayüze (UART, SPI, I2C …) konmuş her netin gerçekten o
  arayüze ait bir entegre pinine ulaşıp ulaşmadığını bakar (seri direnç/ferrit/
  koruma elemanı üzerinden de). Hiçbir entegreye ulaşmayan ya da yalnız ilgisiz
  pinlere giden net arayüzden çıkarılır;
* **güç** — rail tüketicisi sayılan entegrenin o rail’e gerçekten besleme pini ile
  bağlı olup olmadığını, rail geriliminin entegrenin datasheet aralığında olup
  olmadığını denetler; hiçbir şeyi beslemeyen ve kaynağı olmayan rail’i çıkarır;
* **bloklar** — devre bloklarının arayüz listesini düzeltilen arayüzlere uyarlar.

Çıktılar (``calistir``):
* ``control_board_<isim>.json`` — düzeltilmiş board JSON'u (+ ``kontrol``
  bölümü: bulgular ve yapılan her değişiklik), mühürlü;
* ``comp_board_<isim>.json`` — iki dosya arasındaki YALNIZ farklar: yol, eski,
  yeni, gerekçe.

İlke: **kanıt yoksa değişiklik yok.** Pin adı bilinmiyorsa, entegre genel amaçlı
pinle (GPIO/IO) bağlanıyorsa, veritabanında kayıt yoksa analiz olduğu gibi
bırakılır ve yalnız bulgu yazılır.
"""
from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from . import muhur
from .buses import _CLASS_LABEL
from .circuits import _CLASS_TO_BLOCK
from .classify import (_DISCRETE_TYPES, _IC_TYPES, classify_component,
                       ic_db_key, is_ic, refdes_prefix)
from .jsonbuild import board_from_json
from .knowledge import pinspec
from .pintypes import name_looks_like_rail

SURUM = 1

HATA, UYARI, BILGI = "hata", "uyarı", "bilgi"

# kural kimliği → (önem, başlık)
KURALLAR = {
    "KNT.TIP": (UYARI, "Parça tipi refdes'iyle çelişiyor — düzeltildi"),
    "KNT.DB_YOK": (BILGI, "Entegrenin veritabanında kaydı yok"),
    "KNT.DB_LLM": (UYARI, "Bilgi LLM kaynaklı — datasheet ile doğrulanmamış"),
    "KNT.BILGI_EKSIK": (BILGI, "Eksik bilgi veritabanından dolduruldu"),
    "KNT.BILGI_FARKLI": (UYARI, "Bilgi veritabanı kaydından farklı — düzeltildi"),
    "KNT.PIN_YOK": (BILGI, "Kartta olan pin veritabanı kaydında yok (kısmi pin listesi)"),
    "KNT.KILIF": (HATA, "Veritabanı kaydının pinleri karttaki pinlerle çelişiyor (kılıf farkı?)"),
    "KNT.AILE_ESLESMESI": (BILGI, "Kayıt aile önekiyle eşleşti — pin bilgisi kullanılmadı"),
    "KNT.PIN_ADI": (UYARI, "Pin adı veritabanıyla uyuşmuyor"),
    "KNT.PIN_TIPI": (UYARI, "Pin tipi veritabanıyla uyuşmuyor — düzeltildi"),
    "KNT.URETICI": (UYARI, "Üretici veritabanı kaydıyla uyuşmuyor"),
    "KNT.ARAYUZ_BOS": (UYARI, "Arayüz neti hiçbir entegreye ulaşmıyor — çıkarıldı"),
    "KNT.ARAYUZ_KANITSIZ": (UYARI, "Arayüz neti o arayüze ait bir pine gitmiyor — çıkarıldı"),
    "KNT.ARAYUZ_BELIRSIZ": (BILGI, "Arayüz neti doğrulanamadı — olduğu gibi bırakıldı"),
    "KNT.RAY_TUKETICI": (UYARI, "Entegre bu rail’e besleme pini ile bağlı değil — tüketiciden çıkarıldı"),
    "KNT.RAY_BOS": (UYARI, "Rail hiçbir şeyi beslemiyor ve kaynağı yok — güç ağacından çıkarıldı"),
    "KNT.RAY_KAYNAKSIZ": (BILGI, "Rail’in kaynağı kartta bulunamadı"),
    "KNT.GERILIM_MUTLAK": (HATA, "Rail gerilimi entegrenin mutlak maksimumunu aşıyor"),
    "KNT.GERILIM_ARALIK": (UYARI, "Rail gerilimi entegrenin çalışma aralığı dışında"),
    "KNT.BLOK_ARAYUZ": (BILGI, "Blok arayüz listesi düzeltilen arayüzlere uyarlandı"),
    "KNT.KOPYA": (BILGI, "circuit_analysis kopyası düzeltilen bölümle eşitlendi"),
    "KNT.BLOK_NET": (UYARI, "Net adından kurulan bloktan doğrulanamayan netler çıkarıldı"),
}


@dataclass
class Bulgu:
    kural: str
    mesaj: str
    yer: str = ""
    duzeltildi: bool = False
    kanit: dict = field(default_factory=dict)

    @property
    def seviye(self) -> str:
        return KURALLAR[self.kural][0]

    def to_dict(self) -> dict:
        d = {"kural": self.kural, "seviye": self.seviye,
             "baslik": KURALLAR[self.kural][1], "yer": self.yer,
             "mesaj": self.mesaj, "duzeltildi": self.duzeltildi}
        if self.kanit:
            d["kanit"] = self.kanit
        return d


@dataclass
class Degisiklik:
    yol: str
    eski: object
    yeni: object
    kural: str
    sebep: str


# ------------------------------------------------------------ arayüz kanıtı
# Pin adı belirteçleri (ad "/", "_", boşluk … ile bölünür). GÜÇLÜ belirteç tek
# başına kanıttır; ZAYIF belirteç (A/B gibi genel adlar) ancak entegrenin tipi
# de o arayüzü anlatıyorsa kanıt sayılır.
_GUCLU = {
    "uart": r"(U?S?ART\d*)?(TXD?|RXD?)\d*|DI|RO|DE|RE|CTS|RTS|T\d+IN|T\d+OUT|R\d+IN|R\d+OUT|RS\d{3}\w*",
    "i2c": r"(I2C\d*)?(SDA|SCL|SDC)\d*|I2C\w*",
    "spi": r"(SPI\d*)?(SCK|SCLK|MOSI|MISO|SDI|SDO|DIN|DOUT|NSS|CSN|NCS|SS|CS|SYNC)\d*|SPI\w*|QSPI\w*",
    "usb": r"(USB\d*)?(DP|DM|D\+|D-)|USB\w*|VBUS",
    "can": r"CAN\w*|CANH|CANL",
    "ethernet": r"MDIO|MDC|RGMII\w*|RMII\w*|TXP|TXN|RXP|RXN|TD\+|TD-|RD\+|RD-|TX_?EN|RX_?DV|CRS_?DV|REF_?CLK|ETH\w*",
    "clock": r"\w*CLK\w*|OSC\w*|XTAL\w*|XIN|XOUT|XI|XO|X1|X2|MCLK|EXTCLK",
    "reset": r"N?RST\w*|RESET\w*|MR|POR\w*|RSTN|RESETN",
    "ddr": r"DQS?\d*\w*|DM\d*|BA\d+|RAS\w*|CAS\w*|WE\w*|CKE\d*|ODT\d*|DDR\w*",
    "pcie": r"PE[RT][PN]\d*|PERST\w*|PCIE\w*|REFCLK\w*",
    "hdmi": r"TMDS\w*|HPD|CEC|DDC\w*|HDMI\w*",
    "sata": r"SATA\w*",
    "lvds": r"LVDS\w*",
    "mipi": r"MIPI\w*|DSI\w*|CSI\w*",
    "rf": r"RF\w*|ANT\w*|LNA\w*",
}
_ZAYIF = {
    "uart": r"A|B|Y|Z|TX\w*|RX\w*",
    "spi": r"CLK|DATA|D\d*",
    "can": r"TXD|RXD|H|L",
    "clock": r"IN|OUT",
}
# entegre tipini anlatan metin (DB komponent_tipi/tanım + karttaki tip/açıklama)
_TIP = {
    "uart": r"uart|usart|rs-?232|rs-?422|rs-?485|transceiver|alıcı-verici|line driver",
    "i2c": r"i2c|i²c|iic|smbus|twi",
    "spi": r"\bspi\b|qspi|microwire|seri (?:arayüz|veri)|serial (?:peripheral|interface)",
    "usb": r"\busb\b",
    "can": r"\bcan\b|can bus|can-fd|can transceiver",
    "ethernet": r"ethernet|\bphy\b|\bmac\b|rgmii|rmii",
    "clock": r"osilatör|oscillator|clock|saat|kristal|crystal|pll",
    "reset": r"reset|supervisor|denetleyici|watchdog",
    "ddr": r"ddr|sdram",
    "pcie": r"pci",
    "hdmi": r"hdmi|tmds|dvi",
    "sata": r"sata",
    "lvds": r"lvds",
    "mipi": r"mipi|dsi|csi",
    "rf": r"\brf\b|anten|antenna|lna|mixer",
}
_GUCLU_RE = {k: re.compile(rf"^(?:{v})$", re.I) for k, v in _GUCLU.items()}
_ZAYIF_RE = {k: re.compile(rf"^(?:{v})$", re.I) for k, v in _ZAYIF.items()}
_TIP_RE = {k: re.compile(v, re.I) for k, v in _TIP.items()}
# genel amaçlı pin (işlevi adından okunamaz): PA9, GPIO3, IO_L12P, RB4, D7 …
_GPIO_RE = re.compile(
    r"^(P[A-Z]{1,2}\d+\w*|P\d+[_.]\d+\w*|GPIO\w*|E?MIO\w*|IO\w*|PIO\w*|"
    r"R[A-K]\d+|D\d+|AD\d+|BANK\w*)$", re.I)
_TOKEN_SPLIT = re.compile(r"[/_\s,;()\[\]~#!]+")
# seri geçiş elemanı: sinyal yolunu kesmeden iki neti birleştirir
_SERI_ONEK = {"R", "RN", "L", "FB", "FL", "F", "TBU", "RT"}
_SERI_TIP = re.compile(r"resist|direnç|induct|bobin|ferrit|ferrite|fuse|sigorta|"
                       r"protector|koruyucu|tbu", re.I)
# besleme pini adı (belirteç bazında): V+, VS, 3V3, VCCIO, AVDD, INTVCC, VREF …
# Kapsayıcıdır: bir entegre ancak HİÇBİR pini buna uymuyorsa raydan çıkarılır.
_BESLEME_ADI = re.compile(
    r"^(?:[+-]?V[+-]|[+-]?VS[+-]?|V(?:CC|DD|EE|IN|BAT|BUS|SUP|IO|L|REF|DRV|PP|P|M)\w*|"
    r"[ADP]V(?:CC|DD|IN)\w*|\d+V\d*\w*|\+\d+\w*|V\d+\w*|PVIN\w*|INTVCC|DRVCC|"
    r"EXTVCC|BOOST\d*|BST\d*|PWR\w*|POWER\w*|SUPPLY\w*)$", re.I)
_SAAT_ELEMANI = re.compile(r"crystal|kristal|oscillat|osilatör|resonat", re.I)
_SERI_DERINLIK = 3


def _belirtecler(name: str | None) -> list[str]:
    return [t for t in _TOKEN_SPLIT.split(name or "") if t]


# ------------------------------------------------------------ gerilim metni
_SAYI = r"[-+]?\d+(?:[.,]\d+)?"
_ARALIK = re.compile(
    rf"({_SAYI})\s*V?\s*(?:ile|–|—|-|to|~|…|\.\.\.?)\s*\+?({_SAYI})\s*V(?![a-z])", re.I)
_MUTLAK = re.compile(
    rf"(?:mutlak\s*maks\w*\.?|abs(?:olute)?\.?\s*max\w*\.?)[^0-9+\-]{{0,25}}({_SAYI})\s*V",
    re.I)


def _sayi(text: str) -> float:
    return float(text.replace(",", "."))


_MUTLAK_ARALIK = re.compile(
    rf"^[^0-9+\-]{{0,25}}({_SAYI})\s*V?\s*(?:ile|–|—|-|to|~|…|\.\.\.?)\s*"
    rf"(\+?{_SAYI})\s*V", re.I)
_MINMAX = re.compile(
    rf"({_SAYI})\s*V\s*min\w*\.?\s*[/,;]?\s*(?:ile\s*|to\s*)?({_SAYI})\s*V\s*max", re.I)
_MIN_MAX = re.compile(
    rf"\bmin\w*\.?\s*({_SAYI})\s*V\s*[,/;]?\s*max\w*\.?\s*({_SAYI})\s*V", re.I)
# "(VDD = 4.75 V to 5.25 V)" gibi KOŞUL parantezleri pinin aralığı değildir
_KOSUL = re.compile(r"\([^)]*=[^)]*\)")


def gerilim_araligi(text: str | None) -> tuple[float | None, float | None, float | None]:
    """'2.3 V – 5.5 V çalışma; mutlak maks. 7 V' → (2.3, 5.5, 7.0).

    Ayrıca: "VDD 2.7 V min / 5.25 V max", "Min 2.7 V, Max 3.6 V". Mutlak
    maksimum aralık olarak yazılmışsa ("-0.3 V to +7 V", "-0.6 V … 4 V") ÜST
    sınır alınır. Üst sınır göreli ise ("-0.3 V to VDD + 0.3 V") mutlak
    maksimum bilinmez sayılır; alt sınır (-0.3) üst sınır gibi kullanılmaz.
    Metinde bulunmayan değer None kalır, tahmin yapılmaz.
    """
    if not text:
        return None, None, None
    vmin = vmax = vabs = None
    gövde = text
    m = _MUTLAK.search(text)
    if m:
        kuyruk = text[m.end(0) - len(m.group(0)):]
        bas = re.match(r"(?:mutlak\s*maks\w*\.?|abs(?:olute)?\.?\s*max\w*\.?)", kuyruk, re.I)
        sonrasi = kuyruk[bas.end():] if bas else kuyruk
        r = _MUTLAK_ARALIK.match(sonrasi) or re.match(
            rf"^[^0-9+\-]{{0,6}}min\w*\.?\s*({_SAYI})\s*V\s*[,/;]?\s*max\w*\.?\s*"
            rf"(\+?{_SAYI})\s*V", sonrasi, re.I)
        if r:
            vabs = max(abs(_sayi(r.group(1))), abs(_sayi(r.group(2))))
        else:
            v = _sayi(m.group(1))
            vabs = v if v > 0 else None
        # mutlak maksimum cümlesini aralık aramasından çıkar ("40 V" aralık değil)
        son = re.search(r"[;\n]|\.\s|\)$|$", sonrasi)
        bitis = (len(text) - len(sonrasi)) + (son.start() if son else len(sonrasi))
        gövde = text[:m.start()] + " " + text[bitis:]
    gövde = _KOSUL.sub(" ", gövde)
    for kalip in (_MINMAX, _MIN_MAX, _ARALIK):
        m = kalip.search(gövde)
        if m:
            a, b = _sayi(m.group(1)), _sayi(m.group(2))
            if a <= b:
                vmin, vmax = a, b
                break
    return vmin, vmax, vabs


# ------------------------------------------------------------ ana sınıf
class _Kontrol:
    def __init__(self, board_json: dict, icdb):
        icerik, _ = muhur.ayir(board_json)
        self.kaynak = icerik
        self.j = copy.deepcopy(icerik)
        self.icdb = icdb
        self.bulgular: list[Bulgu] = []
        self.degisiklikler: list[Degisiklik] = []
        self.board = board_from_json(self.j)
        self.have_bom = bool((self.j.get("board") or {}).get("have_bom"))
        self.comps = {c["refdes"]: c for c in self.j.get("components") or []
                      if isinstance(c, dict) and isinstance(c.get("refdes"), str)}
        self.nets = {n["name"]: n for n in self.j.get("nets") or []
                     if isinstance(n, dict) and isinstance(n.get("name"), str)}
        self._kayit_onbellek: dict[str, dict | None] = {}
        self.sinifi_kalkan: dict[str, str] = {}   # net → kaldırılan sınıf

    # ---------------------------------------------------------- yardımcılar
    def bulgu(self, kural, mesaj, yer="", duzeltildi=False, **kanit):
        self.bulgular.append(Bulgu(kural, mesaj, yer, duzeltildi,
                                   {k: v for k, v in kanit.items() if v not in (None, [], {})}))

    def degistir(self, hedef: dict, alan: str, yeni, yol: str, kural: str,
                 sebep: str) -> None:
        eski = hedef.get(alan)
        if eski == yeni:
            return
        if yeni is None:
            hedef.pop(alan, None)
        else:
            hedef[alan] = yeni
        self.degisiklikler.append(Degisiklik(yol, eski, yeni, kural, sebep))

    def kayit(self, refdes: str) -> dict | None:
        """Parçanın DB kaydı (anahtar: BOM üretici PN; BOM yoksa parça no)."""
        if refdes in self._kayit_onbellek:
            return self._kayit_onbellek[refdes]
        rec = None
        comp = self.board.components.get(refdes)
        if comp is not None and self.icdb is not None:
            key = ic_db_key(comp, self.have_bom)
            if key:
                try:
                    rec = self.icdb.get(key)
                except Exception:  # noqa: BLE001 — bozuk kayıt kontrolü durdurmaz
                    rec = None
        self._kayit_onbellek[refdes] = rec
        return rec

    def tam_kayit(self, refdes: str) -> dict | None:
        """Yalnız BİREBİR (ya da alias) eşleşen, doğrulanmış kayıt.

        Pin numarası/elektriksel sınır gibi kılıfa bağlı bilgi aile önekiyle
        eşleşen kayıttan alınmaz — o kayıt başka bir kılıfın numaralarını
        taşıyabilir."""
        rec = self.kayit(refdes)
        if rec is None or rec.get("source") == "llm":
            return None
        return rec if (rec.get("matched_by") or "birebir") in ("birebir", "alias") else None

    def pin_adi(self, refdes: str, pin: str) -> str | None:
        comp = self.comps.get(refdes) or {}
        for p in comp.get("pins") or []:
            if str(p.get("pin")) == str(pin) and p.get("name"):
                return p["name"]
        rec = self.tam_kayit(refdes)
        ent = ((rec or {}).get("pinout") or {}).get(str(pin))
        if isinstance(ent, dict):
            return ent.get("name")
        return None

    def ic_metni(self, refdes: str) -> str:
        comp = self.comps.get(refdes) or {}
        parcalar = [comp.get("type"), comp.get("description"), comp.get("function")]
        rec = self.kayit(refdes) or {}
        temel = rec.get("temel_bilgiler") or {}
        parcalar += [temel.get("komponent_tipi"), temel.get("tanim"),
                     temel.get("urun_ailesi"), rec.get("category"),
                     (rec.get("teknik_ozellikler") or {}).get("Arayüz tipi")]
        return " ".join(str(p) for p in parcalar if p)

    def net_sinifi(self, name: str) -> str | None:
        n = self.nets.get(name)
        return n.get("class") if n else None

    # ---------------------------------------------------------- 0) tipler
    def tipler(self) -> None:
        """Refdes'i ayrık/pasif parça diyen ama ENTEGRE tipi taşıyan parçalar.

        Eski sürümde parça numarası kalıpları dirençlere de uygulanıyordu:
        Yageo RC0402FR-07402RL'deki "7402" 74xx lojik kalıbına uyup 402 Ω'luk
        direnç "Logic" (entegre) oluyordu. Aynı hata bütün analizi etkiler —
        önce tip düzeltilir, sonraki denetimler doğru tiple çalışır.
        """
        self.tipi_duzelen: set[str] = set()
        for refdes in sorted(self.comps):
            comp = self.board.components.get(refdes)
            if comp is None:
                continue
            eski = comp.type
            comp.type = None
            beklenen = classify_component(comp)
            comp.type = eski
            if beklenen not in _DISCRETE_TYPES or eski == beklenen:
                continue
            if not (eski in _IC_TYPES or eski in (None, "Unknown")
                    or (eski == "Transformer" and beklenen == "TestPoint")):
                continue           # LED gibi daha özel bir tip korunur
            comp.type = beklenen
            self.tipi_duzelen.add(refdes)
            self.degistir(self.comps[refdes], "type", beklenen,
                          f"$.components[{refdes}].type", "KNT.TIP",
                          f"refdes öneki '{refdes_prefix(refdes)}' → {beklenen}")
            self.bulgu("KNT.TIP",
                       f"{refdes} ({comp.manufacturer_pn or comp.part_number or comp.value or '?'}): "
                       f"tipi '{eski}' yazılmış, refdes'e göre '{beklenen}'"
                       + (" — entegre sanılmıştı; kartı yeni sürümle yeniden "
                          "işlemek analiz bölümlerini de düzeltir"
                          if eski in _IC_TYPES else ""),
                       refdes, duzeltildi=True, eski=eski, yeni=beklenen)

    # ---------------------------------------------------------- 1) malzeme
    def malzeme(self) -> None:
        for refdes in sorted(self.comps):
            comp_j = self.comps[refdes]
            comp = self.board.components.get(refdes)
            if comp is None:
                continue
            rec = self.kayit(refdes)
            ic = is_ic(comp)
            yer = f"{refdes} ({comp.manufacturer_pn or comp.part_number or '?'})"
            if rec is None:
                if ic and (comp.manufacturer_pn or not self.have_bom):
                    self.bulgu("KNT.DB_YOK",
                               f"{yer}: veritabanında kayıt yok — pin ve analiz "
                               "bilgisi doğrulanamadı", refdes,
                               anahtar=ic_db_key(comp, self.have_bom))
                continue
            if rec.get("source") == "llm":
                self.bulgu("KNT.DB_LLM", f"{yer}: veritabanı kaydı LLM'den "
                           "otomatik alınmış, datasheet ile doğrulanmamış", refdes)
                continue      # doğrulanmamış bilgiyle düzeltme yapılmaz
            self._parca_bilgisi(refdes, comp_j, rec, yer)
            self._pinler(refdes, comp_j, rec, yer)
        self._ic_knowledge()

    def _parca_bilgisi(self, refdes, comp_j, rec, yer) -> None:
        info = _bilgi(rec)
        temel = rec.get("temel_bilgiler") or {}
        yol = f"$.components[{refdes}]"
        alanlar = {
            "function": info.get("summary") or temel.get("tanim"),
            "intended_use": info.get("intended_use"),
            "how_it_works": info.get("how_it_works"),
            "key_specs": info.get("key_specs") or None,
        }
        eslesme = rec.get("matched_by") or "birebir"
        comp = self.board.components.get(refdes)
        anahtar = ic_db_key(comp, self.have_bom) if comp else None
        # Pasif AİLE kaydı (CRCW, GRM …) genel bir seri anlatısıdır; parçanın
        # kendi bilgisi gibi yazılmaz. Entegrede ya da birebir eşleşmede yazılır.
        if eslesme not in ("birebir", "alias") and not (comp and is_ic(comp)):
            alanlar = {}
        # Parçadaki intended_use/how_it_works/key_specs board JSON'unda
        # ic_knowledge[anahtar]'dan türetilir (jsonbuild); ikisi aynı kalsın
        # diye bilgi önce ic_knowledge'a yazılır.
        if alanlar and anahtar and any(alanlar.values()):
            self._bilgi_girdisi(anahtar, info)
        doldurulan, degisen = [], []
        for alan, yeni in alanlar.items():
            if not yeni:
                continue
            eski = comp_j.get(alan)
            if eski == yeni:
                continue
            kural = "KNT.BILGI_EKSIK" if not eski else "KNT.BILGI_FARKLI"
            self.degistir(comp_j, alan, yeni, f"{yol}.{alan}", kural,
                          f"{alan} veritabanı kaydından alındı "
                          f"({rec.get('part_number')}, eşleşme: {eslesme})")
            (doldurulan if not eski else degisen).append(alan)
        if doldurulan:
            self.bulgu("KNT.BILGI_EKSIK", f"{yer}: boş alanlar veritabanından "
                       f"dolduruldu: {', '.join(doldurulan)}", refdes,
                       duzeltildi=True, alanlar=doldurulan)
        if degisen:
            self.bulgu("KNT.BILGI_FARKLI", f"{yer}: veritabanı kaydından farklı "
                       f"alanlar kayıtla değiştirildi: {', '.join(degisen)}",
                       refdes, duzeltildi=True, alanlar=degisen)
        # üretici: BOM verisidir — boşsa doldurulur, çelişki yalnız bildirilir
        db_uretici = temel.get("uretici") or rec.get("manufacturer")
        # aile kaydı birden çok üreticiyi anlatabilir ("Vishay VJ / Samsung CL")
        if db_uretici and eslesme in ("birebir", "alias"):
            mevcut = comp_j.get("manufacturer")
            if not mevcut:
                self.degistir(comp_j, "manufacturer", db_uretici,
                              f"{yol}.manufacturer", "KNT.BILGI_EKSIK",
                              "üretici boştu, veritabanından dolduruldu")
                self.bulgu("KNT.BILGI_EKSIK", f"{yer}: üretici boştu, "
                           f"veritabanından dolduruldu ({db_uretici})", refdes,
                           duzeltildi=True, alan="manufacturer")
            elif not _uretici_uyumlu(mevcut, db_uretici):
                self.bulgu("KNT.URETICI", f"{yer}: kartta '{mevcut}', "
                           f"veritabanında '{db_uretici}'", refdes,
                           kart=mevcut, veritabani=db_uretici)

    def _bilgi_girdisi(self, anahtar: str, info: dict) -> None:
        bilgi = self.j.setdefault("ic_knowledge", {})
        if not isinstance(bilgi, dict):
            return
        eski = bilgi.get(anahtar)
        if eski is None:
            bilgi[anahtar] = dict(info)
            self.degisiklikler.append(Degisiklik(
                f"$.ic_knowledge.{anahtar}", None, "(veritabanı kaydının bilgi özeti)",
                "KNT.BILGI_EKSIK", "bilgi katmanında girdi yoktu, veritabanından eklendi"))
        # var olan girdi _ic_knowledge() adımında kayıtla tazelenir

    def _pinler(self, refdes, comp_j, rec, yer) -> None:
        pinout = {str(k): v for k, v in (rec.get("pinout") or {}).items()
                  if isinstance(v, dict)}
        if not pinout:
            return
        eslesme = rec.get("matched_by") or "birebir"
        if eslesme not in ("birebir", "alias"):
            # aile kaydı başka bir kılıfın pin numaralarını taşıyabilir
            comp = self.board.components.get(refdes)
            if not (comp and is_ic(comp)):
                return            # pasif seri kayıtları zaten aile kaydıdır
            self.bulgu("KNT.AILE_ESLESMESI",
                       f"{yer}: kayıt '{rec.get('part_number')}' ile {eslesme} "
                       "eşleşti — pin bilgisi bu kayıttan alınmadı", refdes,
                       kayit=rec.get("part_number"))
            return
        pins = comp_j.get("pins") or []
        pinout = _ada_gore_eslestir(pinout, pins)
        # kılıf farkı: ortak pinlerde adlar çoğunlukla çelişiyorsa kayıt başka
        # bir kılıfa aittir → hiçbir pine dokunulmaz
        celisen, uyan = [], 0
        for p in pins:
            ent = pinout.get(str(p.get("pin")))
            if ent and p.get("name") and ent.get("name"):
                if _ad_uyumlu(p["name"], ent["name"]):
                    uyan += 1
                else:
                    celisen.append(f"{p.get('pin')}: {p['name']}≠{ent['name']}")
        if celisen and len(celisen) >= uyan:
            self.bulgu("KNT.KILIF",
                       f"{yer}: {len(celisen)} pinin adı kayıttakiyle çelişiyor "
                       f"({'; '.join(celisen[:5])}) — kayıt başka bir kılıfa ait "
                       "olabilir; pin bilgisi DEĞİŞTİRİLMEDİ", refdes,
                       celisen=celisen[:40], uyan=uyan)
            return
        eksik = [str(p.get("pin")) for p in pins if str(p.get("pin")) not in pinout]
        if eksik:
            self.bulgu("KNT.PIN_YOK",
                       f"{yer}: kartta {len(eksik)} pin kayıtta yok "
                       f"({', '.join(eksik[:8])}{' …' if len(eksik) > 8 else ''}) "
                       "— bu pinler denetlenmedi", refdes, pinler=eksik[:40],
                       kayit_pin_sayisi=len(pinout))
        for p in pins:
            num = str(p.get("pin"))
            ent = pinout.get(num)
            if ent is None:
                continue
            db_ad = ent.get("name")
            kart_ad = p.get("name")
            yol = f"$.components[{refdes}].pins[{num}]"
            if kart_ad and db_ad and not _ad_uyumlu(kart_ad, db_ad):
                self.bulgu("KNT.PIN_ADI",
                           f"{yer} pin {num}: kartta '{kart_ad}', veritabanında "
                           f"'{db_ad}' — pin bilgisi değiştirilmedi", refdes,
                           pin=num, kart=kart_ad, veritabani=db_ad)
                continue
            if not kart_ad and db_ad:
                self.degistir(p, "name", db_ad, f"{yol}.name", "KNT.BILGI_EKSIK",
                              "pin adı boştu, veritabanından alındı")
            db_tip = pinspec.canon_type(ent.get("type")) if ent.get("type") else None
            if db_tip and p.get("pintype") != db_tip \
                    and not _tip_daha_ozel(p.get("pintype"), db_tip, kart_ad or db_ad):
                kural = "KNT.PIN_TIPI" if p.get("pintype") else "KNT.BILGI_EKSIK"
                self.degistir(p, "pintype", db_tip, f"{yol}.pintype", kural,
                              f"pin tipi veritabanı kaydından ({db_ad or num})")
                if kural == "KNT.PIN_TIPI":
                    self.bulgu(kural, f"{yer} pin {num} ({db_ad}): kartta "
                               f"'{_eski(self.degisiklikler)}', veritabanında "
                               f"'{db_tip}'", refdes, duzeltildi=True, pin=num)
            for alan, kaynak in (("function", "desc"), ("electrical", "electrical"),
                                 ("connection", "connection")):
                yeni = ent.get(kaynak)
                if yeni and p.get(alan) != yeni:
                    kural = "KNT.BILGI_FARKLI" if p.get(alan) else "KNT.BILGI_EKSIK"
                    self.degistir(p, alan, yeni, f"{yol}.{alan}", kural,
                                  f"pin {alan} bilgisi veritabanı kaydından")

    def _ic_knowledge(self) -> None:
        """``ic_knowledge`` girdilerini veritabanı kaydıyla tazeler."""
        bilgi = self.j.get("ic_knowledge")
        if not isinstance(bilgi, dict):
            return
        refs_by_key: dict[str, str] = {}
        for refdes, comp in self.board.components.items():
            key = ic_db_key(comp, self.have_bom)
            if key:
                refs_by_key.setdefault(key, refdes)
        for key in sorted(bilgi):
            eski = bilgi[key]
            refdes = refs_by_key.get(key)
            rec = self.kayit(refdes) if refdes else (
                self.icdb.get(key) if self.icdb is not None else None)
            if rec is None or rec.get("source") == "llm":
                if isinstance(eski, dict) and \
                        str(eski.get("knowledge_source") or "").startswith("llm"):
                    self.bulgu("KNT.DB_LLM", f"ic_knowledge[{key}]: bilgi LLM "
                               "cevabından, veritabanında doğrulanmış kayıt yok", key)
                continue
            taze = _bilgi(rec)
            if not isinstance(eski, dict):
                continue
            farkli = {k: v for k, v in taze.items() if eski.get(k) != v}
            if not farkli:
                continue
            yeni = {**eski, **farkli}
            self.degisiklikler.append(Degisiklik(
                f"$.ic_knowledge.{key}", {k: eski.get(k) for k in farkli},
                farkli, "KNT.BILGI_FARKLI",
                "bilgi katmanı veritabanı kaydıyla tazelendi"))
            bilgi[key] = yeni
            self.bulgu("KNT.BILGI_FARKLI", f"ic_knowledge[{key}]: "
                       f"{len(farkli)} alan veritabanı kaydıyla tazelendi "
                       f"({', '.join(sorted(farkli)[:6])})", key, duzeltildi=True)

    # ---------------------------------------------------------- 2) arayüz
    def _ulasilan(self, net: str) -> tuple[list[tuple[str, str]], list[str]]:
        """Netten (seri elemanlar üzerinden) ulaşılan entegre pinleri ve
        entegre olmayan uç elemanlar."""
        ic_pinleri: list[tuple[str, str]] = []
        diger: list[str] = []
        gorulen = {net}
        sinir = [net]
        for _ in range(_SERI_DERINLIK + 1):
            sonraki = []
            for n in sinir:
                net_j = self.nets.get(n) or {}
                for c in net_j.get("connections") or []:
                    r, pin = c.get("refdes"), str(c.get("pin"))
                    comp = self.board.components.get(r)
                    if comp is None:
                        continue
                    if is_ic(comp):
                        ic_pinleri.append((r, pin))
                        continue
                    diger.append(r)
                    karsi = self._seri_karsi(r, pin)
                    if karsi and karsi not in gorulen:
                        gorulen.add(karsi)
                        sonraki.append(karsi)
            sinir = sonraki
            if not sinir:
                break
        return sorted(set(ic_pinleri)), sorted(set(diger))

    def _seri_karsi(self, refdes: str, pin: str) -> str | None:
        comp = self.comps.get(refdes) or {}
        bagli = [p for p in comp.get("pins") or [] if p.get("net")]
        if len(bagli) != 2:
            return None
        tip = f"{comp.get('type') or ''} {comp.get('description') or ''}"
        if refdes_prefix(refdes) not in _SERI_ONEK and not _SERI_TIP.search(tip):
            return None
        karsi = next((p["net"] for p in bagli if str(p.get("pin")) != pin), None)
        if karsi is None or self.net_sinifi(karsi) in ("power", "ground"):
            return None
        return karsi

    def _net_kaniti(self, net: str, sinif: str) -> dict:
        ic_pinleri, diger = self._ulasilan(net)
        kanitlar, belirsiz, ilgisiz = [], [], []
        for r, pin in ic_pinleri:
            ad = self.pin_adi(r, pin)
            etiket = f"{r}.{pin}" + (f" ({ad})" if ad else "")
            if not ad:
                belirsiz.append(etiket)
                continue
            tokenler = _belirtecler(ad)
            guclu = _GUCLU_RE.get(sinif)
            zayif = _ZAYIF_RE.get(sinif)
            tip_uyar = bool(_TIP_RE.get(sinif) and _TIP_RE[sinif].search(self.ic_metni(r)))
            if guclu and any(guclu.match(t) for t in tokenler):
                kanitlar.append(etiket)
            elif zayif and tip_uyar and any(zayif.match(t) for t in tokenler):
                kanitlar.append(etiket)
            elif any(_GPIO_RE.match(t) for t in tokenler) or guclu is None:
                belirsiz.append(etiket)
            else:
                ilgisiz.append(etiket)
        if sinif == "clock":
            for r in diger:
                comp = self.comps.get(r) or {}
                if _SAAT_ELEMANI.search(f"{comp.get('type')} {comp.get('description')}") \
                        or refdes_prefix(r) in ("Y", "X", "XTAL", "OSC"):
                    kanitlar.append(r)
        return {"kanit": kanitlar, "belirsiz": belirsiz, "ilgisiz": ilgisiz,
                "entegresiz": not ic_pinleri, "diger": diger}

    def arayuzler(self) -> None:
        buses = self.j.get("buses")
        if not isinstance(buses, dict):
            return
        yeni_liste = []
        for item in buses.get("interfaces") or []:
            if not isinstance(item, dict):
                yeni_liste.append(item)
                continue
            sinif = item.get("class")
            etiket = item.get("type") or sinif
            uyeler = list(item.get("members") or [])
            kalan, cikan = [], []
            neden: dict[str, str] = {}
            for net in uyeler:
                if net not in self.nets:
                    kalan.append(net)
                    continue
                k = self._net_kaniti(net, sinif)
                if k["kanit"]:
                    kalan.append(net)
                    continue
                if k["entegresiz"]:
                    cikan.append(net)
                    neden[net] = "KNT.ARAYUZ_BOS"
                    self.bulgu("KNT.ARAYUZ_BOS",
                               f"'{net}' {etiket} arayüzünde ama hiçbir entegreye "
                               "ulaşmıyor (yalnız "
                               + (", ".join(k["diger"][:6]) or "bağlantısız")
                               + ") — boş sinyal, arayüzden çıkarıldı",
                               net, duzeltildi=True, sinif=sinif,
                               ulasilan=k["diger"][:20])
                elif k["belirsiz"]:
                    kalan.append(net)
                    self.bulgu("KNT.ARAYUZ_BELIRSIZ",
                               f"'{net}' {etiket} arayüzünde; ulaştığı pinlerin "
                               "işlevi adından okunamıyor ("
                               + ", ".join(k["belirsiz"][:6])
                               + ") — doğrulanamadı, bırakıldı", net,
                               sinif=sinif, pinler=k["belirsiz"][:20])
                else:
                    cikan.append(net)
                    neden[net] = "KNT.ARAYUZ_KANITSIZ"
                    self.bulgu("KNT.ARAYUZ_KANITSIZ",
                               f"'{net}' {etiket} arayüzünde ama ulaştığı entegre "
                               "pinlerinin hiçbiri bu arayüze ait değil ("
                               + ", ".join(k["ilgisiz"][:6])
                               + ") — arayüzden çıkarıldı", net, duzeltildi=True,
                               sinif=sinif, pinler=k["ilgisiz"][:20])
            for net in cikan:
                self.sinifi_kalkan[net] = sinif
                self.degistir(self.nets[net], "class", "signal",
                              f"$.nets[{net}].class", neden[net],
                              f"'{sinif}' sınıfı net adından gelmişti; "
                              + ("hiçbir entegreye ulaşmıyor"
                                 if neden[net] == "KNT.ARAYUZ_BOS"
                                 else f"hiçbir {etiket} entegre pinine ulaşmıyor"))
            if not cikan:
                yeni_liste.append(item)
                continue
            yol = f"$.buses.interfaces[{sinif}]"
            yeni_sayi = max(0, int(item.get("net_count") or len(uyeler)) - len(cikan))
            if not kalan and yeni_sayi == 0:
                self.degisiklikler.append(Degisiklik(
                    yol, item, None, "KNT.ARAYUZ_BOS",
                    f"{etiket} arayüzünün hiçbir neti doğrulanamadı — arayüz çıkarıldı"))
                continue
            yeni = {**item, "members": kalan, "net_count": yeni_sayi}
            self.degisiklikler.append(Degisiklik(
                f"{yol}.members", uyeler, kalan, "KNT.ARAYUZ_KANITSIZ",
                f"çıkarılan netler: {', '.join(cikan)}"))
            if yeni_sayi != item.get("net_count"):
                self.degisiklikler.append(Degisiklik(
                    f"{yol}.net_count", item.get("net_count"), yeni_sayi,
                    "KNT.ARAYUZ_KANITSIZ", "çıkarılan net sayısı kadar azaltıldı"))
            yeni_liste.append(yeni)
        if self.sinifi_kalkan:
            buses["interfaces"] = yeni_liste
            self._diff_ve_buslar(buses)

    def _diff_ve_buslar(self, buses: dict) -> None:
        for i, dp in enumerate(buses.get("diff_pairs") or []):
            if not isinstance(dp, dict):
                continue
            if dp.get("p") in self.sinifi_kalkan and dp.get("n") in self.sinifi_kalkan \
                    and dp.get("class") == self.sinifi_kalkan[dp["p"]]:
                self.degistir(dp, "class", "diff",
                              f"$.buses.diff_pairs[{dp['p']}/{dp['n']}].class",
                              "KNT.ARAYUZ_KANITSIZ",
                              "çiftin iki neti de arayüzden çıkarıldı")
        for b in buses.get("buses") or []:
            if not isinstance(b, dict) or not b.get("class"):
                continue
            netler = b.get("nets") or []
            if netler and all(n in self.sinifi_kalkan for n in netler):
                self.degistir(b, "class", None,
                              f"$.buses.buses[{b.get('name') or netler[0]}].class",
                              "KNT.ARAYUZ_KANITSIZ",
                              "bus'ın bütün netleri arayüzden çıkarıldı")

    # ---------------------------------------------------------- 3) güç
    def guc(self) -> None:
        pt = self.j.get("power_tree")
        if not isinstance(pt, dict):
            return
        kalan_raylar = []
        degisti = False
        for ray in pt.get("rails") or []:
            if not isinstance(ray, dict) or ray.get("net") not in self.nets:
                kalan_raylar.append(ray)
                continue
            net = ray["net"]
            tuketiciler = list(ray.get("consumers") or [])
            yeni_tuketiciler = []
            for r in tuketiciler:
                comp_m = self.board.components.get(r)
                if r in self.tipi_duzelen and comp_m is not None and not is_ic(comp_m):
                    self.bulgu("KNT.TIP", f"{r} entegre değil ({comp_m.type}) — "
                               f"'{net}' rail’inin tüketici listesinden çıkarıldı",
                               f"{net}/{r}", duzeltildi=True)
                    continue
                durum = self._besleme_durumu(r, net)
                if durum["besleme"] or durum["bilinmiyor"]:
                    yeni_tuketiciler.append(r)
                    if durum["besleme"]:
                        self._gerilim(r, net, ray.get("voltage"), durum["pinler"])
                    continue
                self.bulgu("KNT.RAY_TUKETICI",
                           f"{r}, '{net}' rail’ine yalnız "
                           + ", ".join(durum["etiketler"])
                           + " ile bağlı — besleme pini değil; tüketiciden çıkarıldı",
                           f"{net}/{r}", duzeltildi=True, pinler=durum["etiketler"])
            if yeni_tuketiciler != tuketiciler:
                degisti = True
                yol = f"$.power_tree.rails[{net}]"
                self.degistir(ray, "consumers", yeni_tuketiciler,
                              f"{yol}.consumers", "KNT.RAY_TUKETICI",
                              "besleme pini ile bağlı olmayan entegreler çıkarıldı")
                if "consumer_count" in ray:
                    self.degistir(ray, "consumer_count", len(yeni_tuketiciler),
                                  f"{yol}.consumer_count", "KNT.RAY_TUKETICI",
                                  "tüketici listesiyle eşitlendi")
            kaynaksiz = not ray.get("produced_by") and not ray.get("sources") \
                and not ray.get("feeds")
            if kaynaksiz and not ray.get("consumers") and not self._ic_baglantisi_var(net) \
                    and self._yuk_var(net):
                # entegre beslemiyor ama LED/direnç/pot gibi yükleri var: ray
                # gerçektir, kaynağı kartta görünmüyor (konnektör/başka kart)
                self.bulgu("KNT.RAY_KAYNAKSIZ",
                           f"'{net}' rail’inin kaynağı/üreticisi kartta bulunamadı "
                           "(yalnız entegre olmayan yükleri var) — bırakıldı", net)
            elif kaynaksiz and not ray.get("consumers") \
                    and not self._ic_baglantisi_var(net):
                degisti = True
                self.bulgu("KNT.RAY_BOS",
                           f"'{net}' güç rail’i sayılmış ama yalnız kondansatöre "
                           "gidiyor (entegre/yük yok), kaynağı/üreticisi de yok — "
                           "güç ağacından çıkarıldı", net, duzeltildi=True)
                self.degisiklikler.append(Degisiklik(
                    f"$.power_tree.rails[{net}]", ray, None, "KNT.RAY_BOS",
                    "beslediği entegre ve kaynağı olmayan rail"))
                if self.nets[net].get("is_power_rail"):
                    self.degistir(self.nets[net], "is_power_rail", None,
                                  f"$.nets[{net}].is_power_rail", "KNT.RAY_BOS",
                                  "rail güç ağacından çıkarıldı")
                continue
            kalan_raylar.append(ray)
        if not degisti:
            return
        silinen = {r["net"] for r in pt.get("rails") or [] if isinstance(r, dict)} \
            - {r["net"] for r in kalan_raylar if isinstance(r, dict)}
        pt["rails"] = kalan_raylar
        if silinen and isinstance(pt.get("roots"), list):
            self.degistir(pt, "roots", [r for r in pt["roots"] if r not in silinen],
                          "$.power_tree.roots", "KNT.RAY_BOS",
                          "çıkarılan rail’ler kök listesinden silindi")
        ozet = pt.get("summary")
        if isinstance(ozet, dict):
            raylar = [r for r in kalan_raylar if isinstance(r, dict)]
            if "rail_count" in ozet:
                self.degistir(ozet, "rail_count", len(raylar),
                              "$.power_tree.summary.rail_count", "KNT.RAY_BOS",
                              "rail sayısı güncellendi")
            if "total_consumers" in ozet:
                self.degistir(ozet, "total_consumers",
                              sum(len(r.get("consumers") or []) for r in raylar),
                              "$.power_tree.summary.total_consumers",
                              "KNT.RAY_TUKETICI", "tüketici sayısı güncellendi")

    def _yuk_var(self, net: str) -> bool:
        """Netin kondansatör dışında bir bağlantısı (yük) var mı?"""
        for c in (self.nets.get(net) or {}).get("connections") or []:
            comp = self.comps.get(c.get("refdes")) or {}
            if (comp.get("type") or "") != "Capacitor" and \
                    refdes_prefix(c.get("refdes") or "") not in ("C", "CE", "CT"):
                return True
        return False

    def _ic_baglantisi_var(self, net: str) -> bool:
        for c in (self.nets.get(net) or {}).get("connections") or []:
            comp = self.board.components.get(c.get("refdes"))
            if comp is not None and is_ic(comp):
                return True
        return False

    def _besleme_durumu(self, refdes: str, net: str) -> dict:
        comp = self.comps.get(refdes) or {}
        rec = self.tam_kayit(refdes) or {}
        pinout = rec.get("pinout") or {}
        pinler = [p for p in comp.get("pins") or [] if p.get("net") == net]
        besleme, bilinmiyor, etiketler = False, False, []
        for p in pinler:
            num = str(p.get("pin"))
            ent = pinout.get(num) if isinstance(pinout.get(num), dict) else {}
            ad = p.get("name") or ent.get("name")
            tip = p.get("pintype") or pinspec.canon_type(ent.get("type"))
            etiketler.append(f"{num}" + (f" ({ad})" if ad else ""))
            if (tip or "").startswith("power") or name_looks_like_rail(ad) \
                    or any(_BESLEME_ADI.match(t) for t in _belirtecler(ad)):
                besleme = True
            elif not ad and not tip:
                bilinmiyor = True
            elif ad and _GPIO_RE.match(ad):
                bilinmiyor = True
        if not pinler:
            bilinmiyor = True
        return {"besleme": besleme, "bilinmiyor": bilinmiyor,
                "etiketler": etiketler, "pinler": pinler}

    def _gerilim(self, refdes: str, net: str, volt, pinler: list) -> None:
        if not isinstance(volt, (int, float)) or volt <= 0:
            return
        rec = self.tam_kayit(refdes)
        if rec is None:
            return
        pinout = rec.get("pinout") or {}
        for p in pinler:
            ent = pinout.get(str(p.get("pin")))
            if not isinstance(ent, dict):
                continue
            ad = p.get("name") or ent.get("name")
            if not (name_looks_like_rail(ad)
                    or (pinspec.canon_type(ent.get("type")) or "").startswith("power")):
                continue
            if re.search(r"gnd|vss|ground|toprak", ad or "", re.I):
                continue
            vmin, vmax, vabs = gerilim_araligi(ent.get("electrical"))
            if vmin is None and vabs is None:
                continue
            yer = f"{net}/{refdes}.{p.get('pin')}"
            etiket = f"{refdes} ({rec.get('part_number')}) pin {p.get('pin')} ({ad})"
            if vabs is not None and volt > vabs:
                self.bulgu("KNT.GERILIM_MUTLAK",
                           f"'{net}' = {volt:g} V; {etiket} mutlak maksimumu "
                           f"{vabs:g} V", yer, ray=net, gerilim=volt, mutlak=vabs)
            elif vmax is not None and volt > vmax * 1.06:
                self.bulgu("KNT.GERILIM_ARALIK",
                           f"'{net}' = {volt:g} V; {etiket} çalışma aralığı "
                           f"{vmin:g}–{vmax:g} V", yer, ray=net, gerilim=volt,
                           aralik=[vmin, vmax])
            elif vmin is not None and volt < vmin * 0.94:
                self.bulgu("KNT.GERILIM_ARALIK",
                           f"'{net}' = {volt:g} V; {etiket} çalışma aralığı "
                           f"{vmin:g}–{vmax:g} V (gerilim düşük)", yer, ray=net,
                           gerilim=volt, aralik=[vmin, vmax])

    # ---------------------------------------------------------- 4) bloklar
    def bloklar(self) -> None:
        if not self.sinifi_kalkan:
            return
        self._sinif_bloklari()
        kalkan_etiket = {_CLASS_LABEL[s] for s in self.sinifi_kalkan.values()
                         if s in _CLASS_LABEL}
        inceleme = (self.j.get("signal_review") or {}).get("found") or []
        for c in self.j.get("circuits") or []:
            det = c.get("details") if isinstance(c, dict) else None
            if not isinstance(det, dict) or not isinstance(det.get("interfaces"), list):
                continue
            netler = set(c.get("nets") or [])
            hala = {_CLASS_LABEL[self.net_sinifi(n)] for n in netler
                    if self.net_sinifi(n) in _CLASS_LABEL}
            hala |= {f.get("label") for f in inceleme
                     if isinstance(f, dict) and f.get("net") in netler}
            yeni = [e for e in det["interfaces"]
                    if e not in kalkan_etiket or e in hala]
            if yeni != det["interfaces"]:
                cikan = sorted(set(det["interfaces"]) - set(yeni))
                self.degistir(det, "interfaces", yeni,
                              f"$.circuits[{c.get('name')}].details.interfaces",
                              "KNT.BLOK_ARAYUZ",
                              f"blokta artık {', '.join(cikan)} neti kalmadı")
                self.bulgu("KNT.BLOK_ARAYUZ",
                           f"'{c.get('name')}' bloğunun arayüz listesinden "
                           f"{', '.join(cikan)} çıkarıldı (bloktaki netler "
                           "doğrulanamadı)", str(c.get("name")), duzeltildi=True)

    def _sinif_bloklari(self) -> None:
        """Net ADINDAN kurulan bloklar (``source: net-heuristic``): sınıfı
        kaldırılan netler bloktan çıkar; üyeler kalan netlerden yeniden
        çıkarılır; neti kalmayan blok silinir."""
        devreler = self.j.get("circuits")
        if not isinstance(devreler, list):
            return
        kalan, silinen = [], []
        for c in devreler:
            if not isinstance(c, dict) or c.get("source") != "net-heuristic":
                kalan.append(c)
                continue
            siniflar = {s for s, ad in _CLASS_TO_BLOCK.items() if ad == c.get("name")}
            netler = list(c.get("nets") or [])
            cikan = [n for n in netler if self.sinifi_kalkan.get(n) in siniflar]
            if not cikan:
                kalan.append(c)
                continue
            yol = f"$.circuits[{c.get('name')}]"
            yeni_netler = [n for n in netler if n not in cikan]
            if not yeni_netler:
                silinen.append(c.get("name"))
                self.degisiklikler.append(Degisiklik(
                    yol, c, None, "KNT.BLOK_NET",
                    f"bloğun bütün netleri ({', '.join(cikan)}) doğrulanamadı — blok çıkarıldı"))
                self.bulgu("KNT.BLOK_NET", f"'{c.get('name')}' bloğu yalnız "
                           f"doğrulanamayan netlerden oluşuyordu ({', '.join(cikan)}) "
                           "— blok çıkarıldı", str(c.get("name")), duzeltildi=True)
                continue
            uyeler = sorted({x.get("refdes") for n in yeni_netler
                             for x in (self.nets.get(n) or {}).get("connections") or []
                             if x.get("refdes")})
            self.degistir(c, "nets", yeni_netler, f"{yol}.nets", "KNT.BLOK_NET",
                          f"doğrulanamayan netler çıkarıldı: {', '.join(cikan)}")
            self.degistir(c, "members", uyeler, f"{yol}.members", "KNT.BLOK_NET",
                          "üyeler kalan netlerden yeniden çıkarıldı")
            det = c.get("details")
            if isinstance(det, dict) and "member_count" in det:
                self.degistir(det, "member_count", len(uyeler),
                              f"{yol}.details.member_count", "KNT.BLOK_NET",
                              "üye sayısı güncellendi")
            self.bulgu("KNT.BLOK_NET", f"'{c.get('name')}' bloğundan "
                       f"{', '.join(cikan)} çıkarıldı", str(c.get("name")),
                       duzeltildi=True)
            kalan.append(c)
        if silinen:
            self.j["circuits"] = kalan
            fb = self.j.get("func_blocks")
            if isinstance(fb, dict) and isinstance(fb.get("counts"), dict):
                sayac: dict[str, int] = {}
                for c in kalan:
                    if isinstance(c, dict) and c.get("block_type"):
                        sayac[c["block_type"]] = sayac.get(c["block_type"], 0) + 1
                if sayac != fb["counts"]:
                    self.degistir(fb, "counts", sayac, "$.func_blocks.counts",
                                  "KNT.BLOK_NET", "çıkarılan bloklar sayımdan düşüldü")
                    if "total" in fb:
                        self.degistir(fb, "total", sum(sayac.values()),
                                      "$.func_blocks.total", "KNT.BLOK_NET",
                                      "blok toplamı güncellendi")
            stats = (self.j.get("board") or {}).get("stats")
            if isinstance(stats, dict) and "circuits" in stats:
                self.degistir(stats, "circuits", len(kalan), "$.board.stats.circuits",
                              "KNT.BLOK_NET", "çıkarılan bloklar kadar azaltıldı")

    # ---------------------------------------------------------- çalıştır
    def _kopyalari_esitle(self) -> None:
        """``circuit_analysis`` üst düzey bölümlerin kopyasıdır; düzeltilen
        bölümler oraya da yansıtılır (iki yer çelişmesin)."""
        ca = self.j.get("circuit_analysis")
        if not isinstance(ca, dict):
            return
        alias = {"topologies": "topology"}
        for key in list(ca):
            if isinstance(ca[key], str):
                continue          # yeni biçim: dizin girdisi, kopya yok
            ust = self.j.get(alias.get(key, key))
            if ca[key] != ust and ca[key] == self.kaynak.get(alias.get(key, key)):
                ca[key] = copy.deepcopy(ust)
                self.degisiklikler.append(Degisiklik(
                    f"$.circuit_analysis.{key}", "(eski bölüm kopyası)",
                    f"(düzeltilmiş $.{alias.get(key, key)} kopyası)",
                    "KNT.KOPYA", "üst düzey bölümdeki düzeltmeler kopyaya yansıtıldı"))

    def calistir(self) -> None:
        self.tipler()
        self.malzeme()
        self.arayuzler()
        self.guc()
        self.bloklar()
        self._kopyalari_esitle()


def _tip_daha_ozel(kart: str | None, db: str, ad: str | None) -> bool:
    """Karttaki tip veritabanındakinden daha özel mi? (o zaman dokunulmaz)

    ``unspecified`` hiçbir şeyi düzeltmez; rail adlı pinde ``power_out``/
    ``power_in``, kaydın genel ``output``/``input``/``passive`` tipinden daha
    çok şey söyler (regülatör VOUT'u güç ağacı için power_out kalmalı).
    """
    if not kart or db == "unspecified":
        return bool(kart) and db == "unspecified"
    if kart.startswith("power") and db in ("output", "input", "passive",
                                           "bidirectional") \
            and name_looks_like_rail(ad):
        return True
    return False


def _bilgi(rec: dict) -> dict:
    """DB kaydı → board JSON'undaki ``ic_knowledge`` girdisi (pipeline ile
    aynı biçim: ``to_info`` + metinden çıkarılan simülasyon sayıları)."""
    from .knowledge.icdb import ICDatabase
    from .knowledge.simparams import with_sim_numbers
    return with_sim_numbers(ICDatabase.to_info(rec))


def _eski(degisiklikler: list[Degisiklik]):
    return degisiklikler[-1].eski if degisiklikler else None


# Pin adı eşanlamlıları (iki uçlu ayrık parçalarda kayıt "Anode/Cathode",
# kart "A/K" diyebilir)
_AD_ES = {"A": "ANODE", "ANOT": "ANODE", "K": "CATHODE", "KATOT": "CATHODE",
          "CATHOD": "CATHODE", "G": "GATE", "D": "DRAIN", "S": "SOURCE"}


def _norm_ad(text: str) -> str:
    n = re.sub(r"[^A-Z0-9+\-]", "", (text or "").upper())
    return _AD_ES.get(n, n)


def _ada_gore_eslestir(pinout: dict, pins: list) -> dict:
    """Kayıt pinleri NUMARA yerine ADLA tutulmuşsa (datasheet numara vermiyor:
    "Anode"/"Cathode", "G"/"S"/"D"), karttaki pin adına göre numaraya bağlar.

    Eşleşme yalnız AD üzerinden yapılır; adı olmayan kart pinine numara
    uydurulmaz (o pin "kayıtta yok" olarak kalır)."""
    if any(str(p.get("pin")) in pinout for p in pins):
        return pinout
    from .knowledge.pinspec import ad_anahtarlari, ad_indeksi
    adlar = {_norm_ad(e.get("name") or k): e for k, e in pinout.items()}
    ek = ad_indeksi((e.get("name") or k, e) for k, e in pinout.items())
    out = dict(pinout)
    for p in pins:
        e = adlar.get(_norm_ad(p.get("name") or "")) or next(
            (ek[x] for x in ad_anahtarlari(p.get("name")) if x in ek), None)
        if e is not None:
            out[str(p.get("pin"))] = e
    return out


def _ad_uyumlu(kart: str, db: str) -> bool:
    """Pin adları aynı pini mi anlatıyor? (aktif-düşük işaretleri, alternatif
    işlev listeleri ve büyük/küçük harf farkı tolere edilir)."""
    a, b = _norm_ad(kart), _norm_ad(db)
    if not a or not b or a == b:
        return True
    from .knowledge.pinspec import ad_uyumlu
    if "(" in (db or "") and ad_uyumlu(kart, db):    # "DATA3 (AS x4) / VCC"
        return True
    ta = {_norm_ad(t) for t in _belirtecler(kart)} - {""}
    tb = {_norm_ad(t) for t in _belirtecler(db)} - {""}
    if ta & tb:
        return True
    # NRST ↔ RST, RESETB ↔ RESET, SHDN ↔ /SHDN …
    for x, y in ((a, b), (b, a)):
        if x.lstrip("N") == y or x.rstrip("BN") == y:
            return True
    return False


_URETICI_GURULTU = {"INC", "LTD", "CORP", "CORPORATION", "CO", "LLC", "GMBH",
                    "AG", "INCORPORATED", "TECHNOLOGY", "TECHNOLOGIES", "SEMI",
                    "SEMICONDUCTOR", "SEMICONDUCTORS", "THE", "AND", "OF",
                    "ELECTRONICS", "DEVICES", "MANUFACTURING", "INSTRUMENTS"}
_URETICI_ESDEGER = {
    "TI": "TEXAS", "ADI": "ANALOG", "LINEAR": "ANALOG", "LT": "ANALOG",
    "MAXIM": "ANALOG", "FAIRCHILD": "ONSEMI", "ON": "ONSEMI",
    "MICROSEMI": "MICROCHIP", "ATMEL": "MICROCHIP", "NEC": "RENESAS",
    "CEL": "RENESAS", "CALIFORNIA": "RENESAS", "INTERSIL": "RENESAS",
    "IR": "INFINEON", "CYPRESS": "INFINEON", "NXP": "NXP", "FREESCALE": "NXP",
}


def _uretici_kokleri(text: str) -> set[str]:
    out = set()
    for t in re.split(r"[^A-Z0-9]+", (text or "").upper()):
        if not t or t in _URETICI_GURULTU:
            continue
        out.add(_URETICI_ESDEGER.get(t, t))
    return out


def _bas_harfler(text: str) -> str:
    return "".join(t[0] for t in re.split(r"[^A-Z0-9]+", (text or "").upper()) if t)


def _uretici_uyumlu(a: str, b: str) -> bool:
    ka, kb = _uretici_kokleri(a), _uretici_kokleri(b)
    if not ka or not kb or ka & kb:
        return True
    # kısaltma: "AMS" ↔ "Advanced Monolithic Systems"
    na, nb = re.sub(r"[^A-Z]", "", a.upper()), re.sub(r"[^A-Z]", "", b.upper())
    return (len(na) >= 2 and na == _bas_harfler(b)) or \
        (len(nb) >= 2 and nb == _bas_harfler(a))


# ------------------------------------------------------------ dış arayüz
def kontrol_et(board_json: dict, icdb=None) -> dict:
    """Board JSON'unu denetler. Dönüş: ``{"control": ..., "comp": ...,
    "bulgular": [...], "degisiklikler": [...]}`` (dosya yazmaz)."""
    if icdb is None:
        from .knowledge.icdb import ICDatabase
        icdb = ICDatabase()
    k = _Kontrol(board_json, icdb)
    k.calistir()
    bulgular = [b.to_dict() for b in k.bulgular]
    degisiklikler = [asdict(d) for d in k.degisiklikler]
    sayac = {s: sum(1 for b in bulgular if b["seviye"] == s) for s in (HATA, UYARI, BILGI)}
    ad = (k.j.get("board") or {}).get("name") or "?"
    zaman = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ozet = {"kart": ad, "tarih": zaman, "surum": SURUM,
            "bulgu": len(bulgular), **sayac,
            "degisiklik": len(degisiklikler),
            "duzeltilen_bulgu": sum(1 for b in bulgular if b["duzeltildi"]),
            "veritabani_kaydi_olan_parca": sum(
                1 for r in k.comps if k._kayit_onbellek.get(r) is not None)}
    control = k.j
    control["kontrol"] = {"ozet": ozet, "bulgular": bulgular,
                          "degisiklikler": degisiklikler}
    comp = {"kart": ad, "tarih": zaman,
            "aciklama": ("Orijinal board JSON ile kontrol katmanının ürettiği "
                         "control board JSON arasındaki YALNIZ farklar."),
            "fark_sayisi": len(degisiklikler),
            "farklar": degisiklikler}
    return {"control": control, "comp": comp, "bulgular": bulgular,
            "degisiklikler": degisiklikler, "ozet": ozet}


def calistir(board_path: str, out_dir: str | None = None, icdb=None) -> dict:
    """Dosyadan okur, iki çıktıyı yazar, özet döndürür."""
    with open(board_path, encoding="utf-8") as fh:
        board_json = json.load(fh)
    sonuc = kontrol_et(board_json, icdb)
    out_dir = out_dir or os.path.dirname(os.path.abspath(board_path))
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(board_path))[0]
    if stem.startswith("board_"):
        stem = stem[len("board_"):]
    control_path = os.path.join(out_dir, f"control_board_{stem}.json")
    comp_path = os.path.join(out_dir, f"comp_board_{stem}.json")
    sonuc["comp"]["kaynak_dosya"] = os.path.basename(board_path)
    sonuc["comp"]["kontrol_dosyasi"] = os.path.basename(control_path)
    muhur.json_yaz(control_path, sonuc["control"])
    with open(comp_path, "w", encoding="utf-8") as fh:
        json.dump(sonuc["comp"], fh, ensure_ascii=False, indent=2)
    sonuc["control_path"] = control_path
    sonuc["comp_path"] = comp_path
    return sonuc


def ozet_metni(sonuc: dict, ayrinti: int = 40) -> str:
    o = sonuc["ozet"]
    satirlar = [
        f"Kart: {o['kart']}",
        f"Bulgu: {o['bulgu']} ({o[HATA]} hata · {o[UYARI]} uyarı · {o[BILGI]} bilgi)"
        f" — {o['duzeltilen_bulgu']} tanesi düzeltildi",
        f"Değişiklik (comp dosyasındaki fark): {o['degisiklik']}",
        f"Veritabanı kaydı bulunan parça: {o['veritabani_kaydi_olan_parca']}",
    ]
    if sonuc.get("control_path"):
        satirlar += [f"Control: {sonuc['control_path']}", f"Comp   : {sonuc['comp_path']}"]
    sira = {HATA: 0, UYARI: 1, BILGI: 2}
    bulgular = sorted(sonuc["bulgular"], key=lambda b: sira[b["seviye"]])
    if bulgular:
        satirlar.append("")
    for b in bulgular[:ayrinti]:
        isaret = "✓" if b["duzeltildi"] else " "
        satirlar.append(f"{b['seviye'].upper():6} {isaret} [{b['kural']}] {b['mesaj']}")
    if len(bulgular) > ayrinti:
        satirlar.append(f"… +{len(bulgular) - ayrinti} bulgu (control dosyasında tam liste)")
    return "\n".join(satirlar)
