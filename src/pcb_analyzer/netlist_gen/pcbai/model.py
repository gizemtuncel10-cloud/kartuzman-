"""Normalize iç veri modeli. Her parser çıktısı buna dönüşür (yol haritası Bölüm 3).

Tek doğruluk kaynağı: ``Board``. ``board_<isim>.json`` ve ``netlist_<isim>.json``
ikisi de bu modelden türetilir; böylece asla çelişmezler.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Pin:
    """Bir komponentin tek bir bacağı ve bağlı olduğu net."""

    refdes: str
    pin: str                      # pin numarası/etiketi, ör. "12" veya "A3"
    name: Optional[str] = None    # pin fonksiyon adı, ör. "PA0", "VDD"
    net: Optional[str] = None     # bağlı net adı
    pintype: Optional[str] = None # power_in / output / bidirectional ... (varsa)
    # pinin GÖREVİ (IC bilgi veritabanından/LLM'den): "I2C saat girişi;
    # hatta pull-up gerekir" gibi tek cümlelik hap bilgi. Netlist bunu taşımaz.
    function: Optional[str] = None
    # ELEKTRİKSEL KARAKTERİSTİK — veri sayfası SINIRI ("+2.7V ile +5.5V DC",
    # "açık drenaj çıkış"). Devre analizinin hesapladığı çalışma noktasıyla
    # (aşağıdaki net gerilimi) KARIŞTIRILMAMALIDIR: biri parçanın kendi
    # özelliği, öteki bu karttaki ölçüm beklentisidir.
    electrical: Optional[str] = None
    # BAĞLANTI ŞEKLİ — veri sayfasının önerdiği kullanım ("100 nF ile güç
    # rayına", "MCU GPIO pinine"). Kartın gerçek bağlantısı ``net`` alanıdır.
    connection: Optional[str] = None

    def key(self) -> str:
        return f"{self.refdes}.{self.pin}"


@dataclass
class Component:
    """Kart üzerindeki tek bir parça (U1, R5, C3 ...)."""

    refdes: str
    part_number: Optional[str] = None          # kurum içi / tasarım parça no
    manufacturer_pn: Optional[str] = None      # üretici parça no (BOM'dan)
    value: Optional[str] = None
    footprint: Optional[str] = None
    type: Optional[str] = None        # IC/Direnç/Kondansatör/Konnektör...
    sheet: Optional[str] = None       # fonksiyonel blok (sheetpath/sayfa)
    manufacturer: Optional[str] = None
    description: Optional[str] = None  # LLM/RAG ile doldurulabilir
    function: Optional[str] = None     # LLM/RAG ile doldurulabilir
    role: Optional[str] = None         # topoloji analizi (deterministik):
                                       # "NRST pull-up → VCC_3V3 (10k)" gibi
    position: Optional[tuple] = None   # (x, y) varsa
    populated: bool = True             # False = DNP (karta dizilmiyor)
    dnp_note: Optional[str] = None     # DNP gerekçesi ("şematik notu [1]" gibi)
    pins: list[Pin] = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # BOM'dan gelen ek alanlar

    @property
    def pin_count(self) -> int:
        return len(self.pins)

    def connected_nets(self) -> list[str]:
        seen: list[str] = []
        for p in self.pins:
            if p.net and p.net not in seen:
                seen.append(p.net)
        return seen


@dataclass
class Net:
    """Bir net = aynı potansiyele bağlı tüm (refdes, pin) çiftleri."""

    name: str
    connections: list[tuple[str, str]] = field(default_factory=list)  # (refdes, pin)
    net_class: Optional[str] = None   # power/ground/signal/clock/diff...
    sheet: Optional[str] = None
    _seen: set = field(default_factory=set, repr=False, compare=False)

    def add(self, refdes: str, pin: str) -> None:
        # set ile O(1) tekrar kontrolü — FPGA kartlarında GND/VCC binlerce
        # bağlantı taşır, liste araması O(n²)'ye dönüyordu
        if not self._seen and self.connections:
            self._seen.update(self.connections)
        key = (refdes, pin)
        if key not in self._seen:
            self._seen.add(key)
            self.connections.append(key)

    @property
    def node_count(self) -> int:
        return len(self.connections)


@dataclass
class Circuit:
    """Fonksiyonel alt-devre (Güç, Saat, USB, RF ...)."""

    name: str
    members: list[str] = field(default_factory=list)   # refdes listesi
    nets: list[str] = field(default_factory=list)
    summary: Optional[str] = None
    source: Optional[str] = None   # sheet / heuristic / ic-centric / llm
    block_type: Optional[str] = None   # funcblocks (deterministik): voltage_regulator…
    evidence: Optional[str] = None     # block_type gerekçesi (deterministik)
    explanation: Optional[str] = None  # LLM anlatısı (yalnız gerçeklere dayanır)
    details: Optional[dict] = None     # blok gerçekleri (deterministik):
                                       # entegreler, roller, güç rayları,
                                       # arayüzler — devre analizini derinleştirir


@dataclass
class Board:
    """Tüm normalize veri. Pipeline'ın tek çıktı nesnesi."""

    name: str
    source_files: list[str] = field(default_factory=list)
    # girdi dosyalarının bulunduğu klasörler (mutlak) — doğrulayıcı K3 için
    # orijinal netlist/BOM'u buradan kendiliğinden bulur
    source_dirs: list[str] = field(default_factory=list)
    components: dict[str, Component] = field(default_factory=dict)  # refdes -> Component
    nets: dict[str, Net] = field(default_factory=dict)             # name -> Net
    circuits: list[Circuit] = field(default_factory=list)
    ic_knowledge: dict = field(default_factory=dict)               # part_number -> bilgi
    analysis: dict = field(default_factory=dict)   # power_tree, (ileride: roles, buses…)
    warnings: list[str] = field(default_factory=list)
    have_bom: bool = False   # BOM verildi mi? Verildiyse malzeme kimliği (ve
                             # entegrelerde bilgi arama anahtarı) BOM'a aittir.

    # ---- yardımcı erişimciler ----
    def component(self, refdes: str) -> Optional[Component]:
        return self.components.get(refdes)

    def net(self, name: str) -> Optional[Net]:
        return self.nets.get(name)

    def get_or_create_net(self, name: str) -> Net:
        n = self.nets.get(name)
        if n is None:
            n = Net(name=name)
            self.nets[name] = n
        return n

    def get_or_create_component(self, refdes: str) -> Component:
        c = self.components.get(refdes)
        if c is None:
            c = Component(refdes=refdes)
            self.components[refdes] = c
        return c

    def stats(self) -> dict:
        return {
            "components": len(self.components),
            "nets": len(self.nets),
            "circuits": len(self.circuits),
            "pins": sum(c.pin_count for c in self.components.values()),
        }
