"""0 Ω köprüler ve kısa devre analizi — devre analizi Faz 9.

Kartlarda 0 Ω direnç / kapalı jumper / 0 Ω link elektriksel olarak **kısa
devredir**: iki ucundaki netler aynı düğümdür. Netlist bunları iki ayrı net
olarak verir (``AGND`` ve ``DGND`` gibi), ama gerçekte tek potansiyeldir.

Bu modül:

1. **Köprüleri bulur** — 2 pinli, değeri 0 Ω olan direnç/jumper (R/JP/LK/SB/W).
   ``populated=False`` (DNP) olanlar köprü SAYILMAZ — dizilmeyen 0 Ω açık
   devredir, bu ayrım kritiktir.
2. **Net gruplarını birleştirir** (union-find) → *elektriksel düğüm*: kısa
   devreler üzerinden aynı potansiyele gelen net kümeleri.
3. **Not düşer**: birleşen netlerin sınıfı farklıysa (ör. iki farklı güç rail’i
   ya da ground ile power) uyarı üretir — gerçek tasarımda AGND/DGND tek
   noktadan birleştirme normaldir, güç rail’lerinin birleşmesi ise şüphelidir.

Çıktı ``board.analysis["shorts"]`` → board JSON ``shorts`` bölümü.
Diğer modüller ``net_alias(board)`` ile "bu net hangi elektriksel düğümde"
sorusunu sorabilir.
"""
from __future__ import annotations

from .classify import refdes_prefix
from .model import Board
from .topology import parse_r

# 0 Ω köprü sayılabilecek refdes önekleri (direnç, jumper, link, solder bridge)
_BRIDGE_PREFIX = {"R", "JP", "LK", "SB", "W", "J"}
# köprü kabul edilen azami direnç (Ω): YALNIZ gerçek 0 Ω. 1 mΩ–100 mΩ değerli
# direnç akım ölçme şöntüdür, bağlantı değildir — üzerindeki gerilim ölçülür
_MAX_SHORT_OHM = 0.0
# değeri metin olarak doğrudan "kısa" anlamına gelen yazımlar
_SHORT_WORDS = {"0", "0R", "0OHM", "0OHMS", "0Ω", "R0", "SHORT", "LINK",
                "JUMPER", "0E", "0.0", "0R0", "DNI0"}


class _UF:
    """Union-find: netleri elektriksel düğümlerde birleştirir."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def is_zero_ohm(comp) -> bool:
    """Parça 0 Ω köprü mü? (değer metni ya da sayısal değeri tam 0 Ω; şönt değil)"""
    val = (comp.value or "").strip()
    if val:
        token = val.upper().replace(" ", "").split("/")[0].strip(",.")
        if token in _SHORT_WORDS:
            return True
        ohm = parse_r(val)
        if ohm is not None and ohm <= _MAX_SHORT_OHM:
            return True
    # değeri olmayan jumper/link: yalnız refdes öneki JP/LK/SB ise köprü say
    if not val and refdes_prefix(comp.refdes) in ("JP", "LK", "SB"):
        return True
    return False


def find_bridges(board: Board) -> list[dict]:
    """Kısa devre yapan 2 pinli parçaları listeler (DNP olanlar hariç).

    Dönen her kayıt: refdes, value, nets (2 net), populated, reason.
    DNP olanlar ayrıca ``populated: False`` ile listelenir ama net
    BİRLEŞTİRMEDE kullanılmaz (açık devre sayılır).
    """
    out: list[dict] = []
    for comp in board.components.values():
        if refdes_prefix(comp.refdes) not in _BRIDGE_PREFIX:
            continue
        if comp.pin_count != 2:
            continue
        nets = [p.net for p in comp.pins if p.net]
        if len(nets) != 2 or nets[0] == nets[1]:
            continue
        if not is_zero_ohm(comp):
            continue
        out.append({
            "refdes": comp.refdes,
            "value": comp.value,
            "nets": sorted(nets),
            "populated": bool(comp.populated),
            "reason": ("0 Ω köprü" if comp.populated
                       else "0 Ω köprü ama DİZİLMİYOR (DNP) — açık devre"),
        })
    out.sort(key=lambda d: d["refdes"])
    return out


def net_alias(board: Board) -> dict[str, str]:
    """net adı → elektriksel düğüm temsilcisi (kısa devreler birleştirilmiş).

    Analiz eden kod ``alias = net_alias(board)`` ile iki netin aynı potansiyelde
    olup olmadığını ``alias[a] == alias[b]`` diye sorabilir.
    """
    uf = _UF()
    for name in board.nets:
        uf.find(name)
    for br in find_bridges(board):
        if br["populated"]:                       # DNP köprü birleştirmez
            uf.union(br["nets"][0], br["nets"][1])
    return {name: uf.find(name) for name in board.nets}


def analyze_shorts(board: Board) -> dict:
    """0 Ω köprüleri ve birleşen net gruplarını çıkarır; analysis'e yazar."""
    from .circuits import annotate_net_classes
    annotate_net_classes(board)

    bridges = find_bridges(board)
    alias = net_alias(board)

    # temsilci → birleşen net listesi (yalnız 2+ üyeli gruplar anlamlı)
    groups: dict[str, list[str]] = {}
    for name, rep in alias.items():
        groups.setdefault(rep, []).append(name)

    merged: list[dict] = []
    warnings: list[str] = []
    for rep, members in sorted(groups.items()):
        if len(members) < 2:
            continue
        members = sorted(members)
        classes = sorted({(board.net(n).net_class or "signal") for n in members})
        vias = sorted({b["refdes"] for b in bridges
                       if b["populated"] and b["nets"][0] in members})
        entry = {"nets": members, "via": vias, "classes": classes,
                 "node": rep}
        merged.append(entry)
        # sınıf karışımı: ground+power ya da iki ayrı power rayı → dikkat
        if "power" in classes and "ground" in classes:
            warnings.append(
                f"{', '.join(members)} 0 Ω ({', '.join(vias)}) ile birleşiyor — "
                f"güç ve ground aynı düğümde! Bağlantıyı doğrulayın")
        elif classes == ["power"] and len(members) > 1:
            warnings.append(
                f"{', '.join(members)} güç rail’leri 0 Ω ({', '.join(vias)}) ile "
                f"birleşik — tek besleme düğümü olarak analiz edildi")

    dnp = [b for b in bridges if not b["populated"]]
    for b in dnp:
        warnings.append(
            f"{b['refdes']}: 0 Ω köprü DİZİLMİYOR (DNP) — "
            f"{' ↔ '.join(b['nets'])} AYRI düğüm sayıldı")

    result = {
        "bridges": bridges,
        "merged_nodes": merged,
        "summary": {
            "bridge_count": sum(1 for b in bridges if b["populated"]),
            "dnp_bridge_count": len(dnp),
            "merged_node_count": len(merged),
            "merged_net_count": sum(len(m["nets"]) for m in merged),
        },
        "warnings": warnings,
    }
    board.analysis["shorts"] = result
    return result
