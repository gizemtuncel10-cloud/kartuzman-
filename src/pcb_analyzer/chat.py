"""Kart hakkında soru-cevap (sohbet).

Kaynak, analizin çıktısı olan kart bilgi JSON'udur (``merged_best.json`` veya ``modelN.json``).
Kartın tamamı modele verilmez: kod soruda geçen refdes, net, blok ve konuları bulur ve yalnız
bunlarla ilgili veriyi seçer (bağlantılar koddan gelir, kesindir). Cevaptaki kartta olmayan
refdes'ler kodla işaretlenir.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .llm.prompts import chat_messages
from .text import fold, natural_key, norm_token, refdes_prefix
from .tokens import estimate_tokens

_REFDES = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,4})(\d{1,5})(?!\d)")          # soruda: "U11in" de olur
_REFDES_STRICT = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,4})(\d{1,5})(?![A-Za-z0-9])")  # cevapta: "C0G" değil
_BLOCK = re.compile(r"^B\d{2,}$")
_PLAIN_REFDES = re.compile(r"^[A-Za-z]{1,4}\d{1,5}$")
_REVIEW_ID = re.compile(r"(?<![A-Za-z0-9])([QMD]\d{1,4})(?![A-Za-z0-9])", re.IGNORECASE)   # Q12, M005, D003

# Soru konuları: katlanmış (aksansız, küçük harf) anahtar kelimeler.
TOPICS = {
    "power": ("besleme", "ray", "guc", "gerilim", "voltaj", "ground", "gnd", "toprak", "regulator", "power"),
    "general": ("genel", "islev", "amac", "ne ise", "ne yapar", "ozet", "kart ne", "karti anlat", "mimari"),
    "test": ("test", "olcum", "olc", "prob"),
    "fault": ("ariza", "bozuk", "calismiyor", "sorun", "hata"),
    "discrepancy": ("uyumsuz", "celis", "datasheet"),
    "dnp": ("dnp", "dizilmeyen", "dizilmemis", "takilmayan", "takilmamis"),
    "uncertain": ("belirsiz", "emin degil", "bilinmeyen"),
    # Tasarım kontrolü sonuçları (kullanıcı isteği, 2026-12-17); yalnız kontrol sonucu yüklüyken kullanılır.
    "review": ("tasarim kontrol", "tasarim analiz", "gozden gecir", "bulgu", "uygunsuz", "uygun degil", "kismen",
               "degerlendirilemedi", "kritiklik", "hata/", "tavsiye/", "islevi etkile", "islevini etkile",
               "kontrol sorusu", "sorular disi"),
}
TOPIC_LABELS = {"power": "besleme/güç", "general": "genel kart özeti", "test": "test bilgisi",
                "fault": "arıza ipuçları", "discrepancy": "uyumsuzluklar", "dnp": "DNP parçalar",
                "uncertain": "belirsizlikler", "review": "tasarım kontrolü sonuçları"}

MAX_COMPONENTS = 8
MAX_NETS = 8
MAX_NEIGHBORS = 15
MAX_NET_CONNECTIONS = 80
HISTORY_TURNS = 6
# Seri yol izleme (kullanıcı bildirimi 2026-11-13: regülatörün PH pini → bobin → ferrit → 5V yolunu model ilk
# soruda göremedi; bağlamda pinin yalnız bir adım komşuları vardı).
MAX_PATH_STEPS = 4
MAX_PATHS_PER_PIN = 3
_SHORT_TYPES = {"inductor", "ferrite", "ferritebead", "bead", "choke"}
_ENDPOINT_CATEGORIES = {"ic", "discrete", "connector"}


def load_board_info(path: Path) -> dict:
    """Kart bilgi JSON'unu okur; sohbet için gereken alanlar yoksa ``ValueError``."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not {"components", "blocks", "verified_rails"} <= doc.keys():
        raise ValueError("Bu dosya kart bilgi JSON'u değil (merged_best.json veya modelN.json seçin).")
    return doc


def net_short(net: str) -> str:
    """Hiyerarşi önekini atar: '/ANALOG/VREF' -> 'VREF'."""
    return net.rstrip("/").rsplit("/", 1)[-1] or net


@dataclass
class Mentions:
    refdes: list[str] = field(default_factory=list)
    nets: list[str] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    review_items: list[str] = field(default_factory=list)     # tasarım kontrolü: Q12, M005, D003
    inherited: bool = False

    @property
    def empty(self) -> bool:
        return not (self.refdes or self.nets or self.blocks or self.topics or self.not_found or self.review_items)

    def describe(self) -> str:
        parts = []
        if self.review_items:
            parts.append("tasarım kontrolü: " + ", ".join(self.review_items))
        if self.refdes:
            parts.append("parça: " + ", ".join(self.refdes))
        if self.nets:
            parts.append("net: " + ", ".join(self.nets))
        if self.blocks:
            parts.append("blok: " + ", ".join(self.blocks))
        if self.topics:
            parts.append(", ".join(TOPIC_LABELS[t] for t in self.topics))
        if self.not_found:
            parts.append("kartta yok: " + ", ".join(self.not_found))
        text = "; ".join(parts) or "genel kart özeti"
        return ("önceki sorudan devam: " if self.inherited else "") + text


class BoardKnowledge:
    """Kart bilgi JSON'u üzerinde dizinler. ``board`` (LoadedBoard) verilirse datasheet'ler de eklenir."""

    def __init__(self, doc: dict, board=None) -> None:
        self.doc = doc
        self.board = board if board is not None and _same_board(doc, board) else None
        self.comps = {c["refdes"]: c for c in doc["components"]}
        self.upper = {r.upper(): r for r in self.comps}
        self.blocks = {b["block_id"]: b for b in doc["blocks"]}
        self.rails = {r["net"]: r for r in doc["verified_rails"]}
        self.prefixes = {refdes_prefix(r) for r in self.comps}
        # Harf+rakam dışındaki refdes'ler ("CHASSIS_R1", "U2.A"): önce bütün olarak aranır, yoksa içlerindeki
        # "R1" / "U2" başka bir parça sanılır.
        self._special_refdes = [
            (re.compile(r"(?<![A-Za-z0-9_])" + re.escape(r) + r"(?![A-Za-z0-9_])", re.IGNORECASE), r)
            for r in sorted(self.comps, key=len, reverse=True) if not _PLAIN_REFDES.match(r)]
        self.net_members: dict[str, list[tuple[str, str]]] = {}
        for c in doc["components"]:
            for p in c["pins"]:
                if p["net"]:
                    self.net_members.setdefault(p["net"], []).append((c["refdes"], p["pin"]))
        # Ad -> net'ler (hiyerarşisiz ve büyük/küçük harf duyarsız eşleşme için).
        self._net_patterns: list[tuple[re.Pattern, str]] = []
        for net in sorted(self.net_members, key=lambda n: -len(net_short(n))):
            short = net_short(net)
            if len(short) < 2 or short.isdigit() or short.upper() in self.upper:
                continue
            pattern = re.compile(r"(?<![A-Za-z0-9_$])" + re.escape(short) + r"(?![A-Za-z0-9_])", re.IGNORECASE)
            self._net_patterns.append((pattern, net))
        self.review: dict | None = None
        self.review_index: dict[str, dict] = {}

    # --- tasarım kontrolü (kullanıcı isteği, 2026-12-17) ---------------------------------------

    def attach_review(self, review: dict | None) -> str | None:
        """Tasarım kontrolü sonucunu (``tasarim_kontrolu.json`` / ``ReviewResult.to_dict()``) bağlar.
        Kart farklıysa ya da doğrulanamıyorsa uyarı metni döndürür (sonuç yine kullanılır)."""
        self.review, self.review_index = None, {}
        if not review:
            return None
        self.review = review
        for a in review.get("answers") or []:
            if isinstance(a, dict) and a.get("qid"):
                self.review_index[str(a["qid"]).upper()] = {**a, "_type": "question"}
        for i in review.get("other_issues") or []:
            if isinstance(i, dict) and i.get("iid"):
                self.review_index[str(i["iid"]).upper()] = {**i, "_type": "issue"}
        own = (self.doc.get("meta") or {}).get("netlist_hash")
        theirs = review.get("netlist_hash")
        if not theirs or not own:
            return "Tasarım kontrolünün kartı doğrulanamadı (netlist özeti yok); aynı kart olduğundan emin olun."
        if theirs != own:
            return "Tasarım kontrolü başka bir netlist'le yapılmış: bulgulardaki parçalar bu kartla uyuşmayabilir."
        return None

    def _refdes_of(self, ref: str) -> str | None:
        ref = str(ref or "").strip()
        if ref in self.comps:
            return ref
        if ref.upper() in self.upper:
            return self.upper[ref.upper()]
        head = ref.rsplit(".", 1)[0]       # "U5.3" -> "U5"
        return self.upper.get(head.upper()) if head != ref else None

    def review_refs(self, item_id: str) -> list[str]:
        """Kontrol kaydında (soru bulguları ya da uyumsuzluk) geçen karttaki parçalar."""
        item = self.review_index.get(item_id.upper()) or {}
        raw = list(item.get("refs") or [])
        for f in item.get("findings") or []:
            raw += list((f or {}).get("refs") or [])
        out: list[str] = []
        for ref in raw:
            r = self._refdes_of(ref)
            if r:
                _add(out, r)
        return out

    def review_item_context(self, item_id: str) -> dict:
        item = self.review_index[item_id.upper()]
        if item["_type"] == "issue":
            keys = ("iid", "kind", "text", "refs", "block_id", "datasheet_claim", "netlist_evidence", "reasoning",
                    "severity", "source", "affects_function", "impact")
            return {"record": "other_issue", **{k: item.get(k) for k in keys if item.get(k) not in (None, "", [])}}
        keys = ("qid", "group", "question", "criticality", "how_to_check", "status", "status_label", "summary",
                "model_notes", "brs")
        out = {"record": "question", **{k: item.get(k) for k in keys if item.get(k) not in (None, "", [], False)}}
        out["findings"] = [{k: v for k, v in (f or {}).items() if k in ("text", "refs", "block_id", "affects_function",
                                                                        "impact") and v not in (None, "", [])}
                           for f in item.get("findings") or []]
        return out

    def _review_brief(self, item: dict) -> dict:
        if item["_type"] == "issue":
            return {"id": item.get("iid"), "type": "other_issue", "severity": item.get("severity"),
                    "text": str(item.get("text") or "")[:200], "refs": (item.get("refs") or [])[:6],
                    "affects_function": item.get("affects_function")}
        return {"id": item.get("qid"), "type": "question", "status": item.get("status_label") or item.get("status"),
                "criticality": item.get("criticality") or None, "question": str(item.get("question") or "")[:200],
                "summary": str(item.get("summary") or "")[:300], "finding_count": len(item.get("findings") or [])}

    def review_overview(self) -> dict:
        r = self.review or {}
        bad = {"uygun_degil", "kismen"}
        answers = [i for i in self.review_index.values() if i["_type"] == "question"]
        issues = [i for i in self.review_index.values() if i["_type"] == "issue"]
        return {"counts": r.get("counts"), "model": r.get("model"), "source": r.get("source"),
                "classified": r.get("classified"),
                "nonconforming": [self._review_brief(a) for a in answers if a.get("status") in bad][:60],
                "not_evaluated": [a.get("qid") for a in answers if a.get("status") == "degerlendirilemedi"],
                "functional_impacts": [{k: f.get(k) for k in ("id", "block_id", "impact", "text")}
                                       for f in (r.get("functional_impacts") or [])][:40],
                "other_issues": [self._review_brief(i) for i in issues][:60],
                "notes": (r.get("notes") or [])[:10]}

    def review_for_parts(self, refdes: list[str]) -> list[dict]:
        wanted = set(refdes)
        out = []
        for item_id, item in self.review_index.items():
            if wanted & set(self.review_refs(item_id)):
                if item["_type"] == "question" and item.get("status") == "uygun" and not item.get("findings"):
                    continue
                out.append(self._review_brief(item))
        return out[:30]

    @property
    def name(self) -> str:
        return self.doc.get("meta", {}).get("board_name") or "kart"

    # --- soru çözümleme ---------------------------------------------------------------

    def _special_spans(self, text: str) -> list[tuple[tuple[int, int], str]]:
        out: list[tuple[tuple[int, int], str]] = []
        for pattern, refdes in self._special_refdes:
            for match in pattern.finditer(text or ""):
                span = match.span()
                if not any(s <= span[0] and span[1] <= e for (s, e), _ in out):
                    out.append((span, refdes))
        return sorted(out)

    def find_mentions(self, question: str) -> Mentions:
        m = Mentions()
        special = self._special_spans(question)
        for _, refdes in special:
            _add(m.refdes, refdes)
        for match in _REFDES.finditer(question):
            if any(s <= match.start() < e for (s, e), _ in special):
                continue
            letters, digits = match.groups()
            token = (letters + digits).upper()
            if token in self.review_index:
                _add(m.review_items, token)
                if token in self.upper and token.startswith("Q"):    # Q12 hem soru hem transistör olabilir
                    _add(m.refdes, self.upper[token])
                continue
            if token in self.upper:
                _add(m.refdes, self.upper[token])
            elif token in self.blocks:
                _add(m.blocks, token)
            elif letters.upper() in self.prefixes and not _BLOCK.match(token):
                _add(m.not_found, token)
        taken: list[tuple[int, int]] = []
        found: list[tuple[int, str]] = []
        for pattern, net in self._net_patterns:      # uzun adlar önce
            for match in pattern.finditer(question):
                span = match.span()
                # Daha uzun bir net adının parçasıysa ('+5V_A' içindeki '+5V') atla.
                if any(s <= span[0] and span[1] <= e for s, e in taken):
                    continue
                taken.append(span)
                found.append((span[0], net))
        for _, net in sorted(found):                 # sorudaki sırayla
            _add(m.nets, net)
        folded = fold(question)
        for topic, words in TOPICS.items():
            if topic == "review" and self.review is None:
                continue
            if any(_has_word(folded, w) for w in words):
                m.topics.append(topic)
        self.add_review_refs(m)
        m.refdes, m.nets = m.refdes[:MAX_COMPONENTS], m.nets[:MAX_NETS]
        return m

    def add_review_refs(self, m: Mentions) -> None:
        """Sorulan kontrol kayıtlarının parçaları da bağlama girer (bulgu gerçek bağlantıyla karşılaştırılsın)."""
        for item_id in m.review_items:
            for r in self.review_refs(item_id):
                if len(m.refdes) >= MAX_COMPONENTS:
                    return
                _add(m.refdes, r)

    # --- bağlam ---------------------------------------------------------------------

    def overview(self) -> dict:
        meta = self.doc.get("meta", {})
        summary = self.doc.get("board_summary") or {}
        return {
            "name": self.name,
            "component_count": len(self.comps),
            "dnp_count": sum(1 for c in self.comps.values() if not c.get("populated", True)),
            "analysis_complete": meta.get("complete"),
            "executive_summary": summary.get("executive"),
            "rails": [{"net": r["net"], "type": r.get("type"), "nominal_voltage": r.get("nominal_voltage")}
                      for r in self.doc["verified_rails"]],
            "blocks": [{"block_id": b["block_id"], "name": b.get("name"), "function": b.get("function"),
                        "component_count": len(b.get("components", [])), "status": b.get("status")}
                       for b in self.doc["blocks"]],
        }

    def pin_label(self, refdes: str, pin: str) -> str:
        """'C7.1 (Capacitor)', dizilmeyen parçada '[DNP]' eki."""
        c = self.comps[refdes]
        kind = c.get("type") or c.get("category") or ""
        return f"{refdes}.{pin}" + (f" ({kind})" if kind else "") + ("" if c.get("populated", True) else " [DNP]")

    # --- seri yol izleme ---------------------------------------------------------------

    def _series_kind(self, refdes: str) -> str | None:
        """İki pinli seri eleman mı: 'short' (bobin, ferrit, 0 Ω; DC'de aynı düğüm) / 'resistor' / None."""
        from .circuit import parse_resistance
        c = self.comps[refdes]
        if len([p for p in c["pins"] if p["net"]]) != 2:
            return None
        t = norm_token(c.get("type") or "")
        prefix = refdes_prefix(refdes)
        if t in _SHORT_TYPES or (not t and prefix in ("L", "IND", "FB")):
            return "short"
        if t in ("resistor", "res") or (not t and prefix == "R"):
            return "short" if parse_resistance(c.get("value")) == 0 else "resistor"
        return None

    def _step_label(self, refdes: str) -> str:
        c = self.comps[refdes]
        what = c.get("value") or c.get("type") or ""
        label = f"{refdes} ({what})" if what else refdes
        return label + ("" if c.get("populated", True) else " [DNP, dizili değil]")

    def _net_end(self, net: str, skip: set[str]) -> str | None:
        """Yolun durduğu net: ray (ad, gerilim) ya da üzerindeki entegre/ayrık/konnektör pinleri; yoksa None."""
        if net in self.rails:
            rail = self.rails[net]
            volt = rail.get("nominal_voltage")
            kind = "ground" if rail.get("type") == "ground" else "ray"
            return f"{net} ({kind}" + (f", {volt:g} V" if isinstance(volt, (int, float)) else "") + ")"
        ends = [self.pin_label(r, pin) for r, pin in self.net_members.get(net, [])
                if r not in skip and self.comps[r].get("category") in _ENDPOINT_CATEGORIES]
        if ends:
            return f"{net}: " + ", ".join(ends[:4]) + (f" (+{len(ends) - 4})" if len(ends) > 4 else "")
        return None

    def _net_brief(self, net: str, skip: set[str]) -> str:
        """Yolun bittiği uçsuz net: üzerindeki diğer parçalar ya da hiçbiri."""
        rest = [self.pin_label(r, pin) for r, pin in self.net_members.get(net, []) if r not in skip]
        if not rest:
            return f"{net} (net'te başka parça yok)"
        return f"{net} (net'te: " + ", ".join(rest[:6]) + (f" +{len(rest) - 6}" if len(rest) > 6 else "") + ")"

    def series_paths(self, refdes: str, net: str) -> list[str]:
        """Pinin net'inden iki pinli seri elemanlar üzerinden yollar ("→ L1 (10uH) → FB3 (ferrit) → 5V (ray, 5 V)").
        Kondansatörden geçmez; entegre/ayrık/konnektör ya da raya ulaşınca durur; DNP parçada durur. Öbür ucunda
        bunlardan biri olmayan net'te sonraki seri parçaya (direnç dahil, ara net adıyla) geçer; devam yoksa net'teki
        diğer parçaları yazar."""
        paths: list[str] = []

        def walk(cur: str, steps: list[str], seen_nets: set[str], seen_parts: set[str]) -> None:
            if len(paths) >= MAX_PATHS_PER_PIN:
                return
            for r, _pin in self.net_members.get(cur, []):
                if r in seen_parts or len(paths) >= MAX_PATHS_PER_PIN:
                    continue
                kind = self._series_kind(r)
                if kind is None:
                    continue
                other = next(p["net"] for p in self.comps[r]["pins"] if p["net"] and p["net"] != cur) \
                    if any(p["net"] and p["net"] != cur for p in self.comps[r]["pins"]) else None
                if other is None or other in seen_nets:
                    continue
                chain = steps + [self._step_label(r)]
                if not self.comps[r].get("populated", True):
                    paths.append(" → ".join(chain + [other]))
                    continue
                own = [pin for x, pin in self.net_members.get(other, []) if x == refdes]
                end = (f"{other}: " + ", ".join(f"{refdes}.{pin}" for pin in own) + " (aynı parçanın pini)" if own
                       else self._net_end(other, seen_parts | {r}))
                if end is not None:
                    paths.append(" → ".join(chain + [end]))
                    continue
                if len(seen_parts) >= MAX_PATH_STEPS:     # seen_parts: sorulan parça + yoldaki parçalar
                    paths.append(" → ".join(chain + [self._net_brief(other, seen_parts | {r})])
                                 + f" … (izleme {MAX_PATH_STEPS} adımda kesildi, yol devam ediyor olabilir)")
                    continue
                # Öbür uçta entegre/konnektör/ray yoksa sonraki seri parçaya geçilir (dirençler dahil; kullanıcı
                # bildirimi, 2026-12-17: RST → R1 → /N$77075 → R2 → 3V3_ADJ yolu R1'de bitiyordu). Devam yoksa
                # net'te ne olduğu yazılır.
                before = len(paths)
                walk(other, chain + [other] if kind == "resistor" else chain, seen_nets | {other}, seen_parts | {r})
                if len(paths) == before and len(paths) < MAX_PATHS_PER_PIN:
                    paths.append(" → ".join(chain + [self._net_brief(other, seen_parts | {r})]))

        if net and net not in self.rails:
            walk(net, [], {net}, {refdes})
        return ["→ " + p for p in paths]

    def component_context(self, refdes: str, with_datasheet: bool) -> dict:
        c = self.comps[refdes]
        block = self.blocks.get(c.get("block_id") or "")
        pins = []
        for p in c["pins"]:
            entry = {"pin": p["pin"], "net": p["net"]}
            for key in ("datasheet_name", "effective_function", "discrepancy_id", "datasheet_electrical",
                        "datasheet_connection", "expected_connection", "check_status", "check_note"):
                if p.get(key):
                    entry[key] = p[key]
            if p["net"] in self.rails:
                rail = self.rails[p["net"]]
                entry["rail"] = rail.get("type")
                if isinstance(rail.get("nominal_voltage"), (int, float)):
                    entry["rail_voltage"] = rail["nominal_voltage"]
                entry["connection_count"] = len(self.net_members[p["net"]])
            elif p["net"]:
                others = [self.pin_label(r, pin) for r, pin in self.net_members[p["net"]] if r != refdes]
                entry["connected_to"] = others[:MAX_NEIGHBORS]
                if len(others) > MAX_NEIGHBORS:
                    entry["more_connections"] = len(others) - MAX_NEIGHBORS
                paths = self.series_paths(refdes, p["net"])
                if paths:
                    entry["path"] = paths
            else:
                entry["net"] = None
                entry["note"] = "bağlantısız"
            pins.append(entry)
        out = {k: c.get(k) for k in ("refdes", "block_id", "category", "type", "mpn", "manufacturer",
                                     "description", "value", "value_source", "populated", "dnp_note",
                                     "datasheet_status", "role", "expected_operation", "key_specs", "confidence",
                                     "circuit_analysis", "operating_limits", "datasheet_specs",
                                     "regulator_analysis", "control_pins", "default_state")}
        out = {k: v for k, v in out.items() if v not in (None, "", {}, [])}
        out["block_name"] = block.get("name") if block else None
        out["pins"] = pins
        discs = [d for d in self.doc.get("discrepancies", []) if d["refdes"] == refdes]
        if discs:
            out["discrepancies"] = discs
        if with_datasheet and self.board is not None:
            ds = self.board.datasheet_for(refdes)
            if ds is not None:
                from .payload import compact_datasheet, connected_pins
                out["datasheet"] = compact_datasheet(ds, connected_pins(self.board, [refdes], ds))
        return out

    def net_context(self, net: str) -> dict:
        members = self.net_members.get(net, [])
        conns = [self.pin_label(r, pin) for r, pin in members[:MAX_NET_CONNECTIONS]]
        blocks = sorted({self.comps[r].get("block_id") for r, _ in members if self.comps[r].get("block_id")})
        out = {"net": net, "connection_count": len(members), "connections": conns, "blocks": blocks}
        if net in self.rails:
            out["rail"] = self.rails[net]
        if len(members) > MAX_NET_CONNECTIONS:
            out["more_connections"] = len(members) - MAX_NET_CONNECTIONS
        tk = self.doc.get("test_knowledge", {})
        tps = [t["refdes"] for t in tk.get("test_points", []) if t["net"] == net]
        out["test_points"] = tps
        dc = next((d for d in tk.get("dc_operating_points", []) if d["net"] == net), None)
        if dc:
            out["dc_voltage"] = dc
        access = next((a for a in tk.get("test_access", {}).get("nets", []) if a["net"] == net), None)
        if access:
            out["test_access"] = {k: access.get(k) for k in ("access", "points", "note", "critical", "critical_reason")}
        return out

    def block_brief(self, block_id: str) -> dict:
        """Sorulan parçanın bloğu: ad, işlev, sinyal akışı (analizde modelin yazdığı; kısa)."""
        b = self.blocks[block_id]
        out = {k: b.get(k) for k in ("block_id", "name", "function", "signal_flow")}
        return {k: v for k, v in out.items() if v}

    def block_context(self, block_id: str) -> dict:
        b = self.blocks[block_id]
        out = {k: b.get(k) for k in ("block_id", "name", "function", "summary", "signal_flow", "supply_rails",
                                     "ground", "interfaces", "status", "source_model", "disputed")}
        out["claims"] = (b.get("claims") or [])[:20]
        out["components"] = [{"refdes": r, "type": self.comps[r].get("type"), "role": self.comps[r].get("role")}
                             for r in sorted(b.get("components", []), key=natural_key) if r in self.comps]
        return out

    def topic_context(self, topic: str, m: Mentions) -> dict:
        tk = self.doc.get("test_knowledge", {})
        summary = self.doc.get("board_summary") or {}
        scope_blocks = set(m.blocks) | {self.comps[r].get("block_id") for r in m.refdes}
        scope_blocks.discard(None)

        def scoped(items, key="block_id"):
            items = items or []
            return [i for i in items if i.get(key) in scope_blocks] if scope_blocks else items

        if topic == "power":
            return {"verified_rails": self.doc["verified_rails"], "power_tree": tk.get("power_tree", []),
                    "power_tree_code": tk.get("power_tree_code", []),
                    "power_architecture": summary.get("power_architecture"),
                    "power_blocks": [b["block_id"] for b in self.doc["blocks"] if b.get("kind") == "power"]}
        if topic == "general":
            return {k: summary.get(k) for k in ("executive", "technical", "power_architecture", "signal_chain",
                                                "interfaces", "test_considerations", "risks")}
        if topic == "test":
            return {"test_points": scoped(tk.get("test_points"))[:120],
                    "expected_measurements": tk.get("expected_measurements", [])[:60],
                    "inaccessible_critical_nets": scoped(tk.get("inaccessible_critical_nets")),
                    "test_plan": scoped(tk.get("test_plan"))[:80],
                    "test_access_summary": tk.get("test_access", {}).get("summary"),
                    "test_access_blocks": scoped(tk.get("test_access", {}).get("blocks")),
                    "test_considerations": summary.get("test_considerations")}
        if topic == "fault":
            return {"fault_hints": scoped(tk.get("fault_hints"))[:40], "risks": summary.get("risks")}
        if topic == "discrepancy":
            discs = self.doc.get("discrepancies", [])
            if m.refdes:
                discs = [d for d in discs if d["refdes"] in m.refdes] or discs
            return {"discrepancies": scoped(discs)[:40]}
        if topic == "dnp":
            dnp = [{"refdes": c["refdes"], "type": c.get("type"), "value": c.get("value"), "dnp_note": c.get("dnp_note"),
                    "pins": [[p["pin"], p["net"]] for p in c["pins"]]}
                   for c in self.comps.values() if not c.get("populated", True)]
            return {"dnp_components": dnp[:60], "dnp_impact": tk.get("dnp_impact", [])}
        if topic == "uncertain":
            return {"uncertainties": self.doc.get("uncertainties", [])[:60]}
        if topic == "review" and self.review is not None:
            out = self.review_overview()
            if m.refdes:
                out["for_asked_parts"] = self.review_for_parts(m.refdes)
            return out
        return {}

    def build_context(self, m: Mentions, budget_tokens: int, chars_per_token: float = 3.0) -> tuple[dict, list[str]]:
        """Soru için kart verisi. Bütçeye sığmayan bölümler atlanır ve adları döndürülür."""
        ctx: dict = {"board": self.overview()}
        if m.not_found:
            ctx["not_found"] = m.not_found
        omitted: list[str] = []
        topics = list(m.topics) or ([] if (m.refdes or m.nets or m.blocks or m.not_found) else ["general"])
        sections: list[tuple[str, str, object]] = []
        for item_id in m.review_items:
            sections.append(("design_review", item_id, lambda i=item_id: self.review_item_context(i)))
        for i, r in enumerate(m.refdes):
            sections.append(("components", r, lambda r=r, i=i: self.component_context(r, with_datasheet=i < 3)))
        for b in m.blocks:
            sections.append(("blocks", b, lambda b=b: self.block_context(b)))
        # Sorulan parçaların blokları (blok başına bir kez; ayrıca sorulan bloklar tam verilir).
        own = []
        for r in m.refdes:
            bid = self.comps[r].get("block_id")
            if bid and bid in self.blocks and bid not in m.blocks and bid not in own:
                own.append(bid)
        for b in own:
            sections.append(("component_blocks", b, lambda b=b: self.block_brief(b)))
        for n in m.nets:
            sections.append(("nets", n, lambda n=n: self.net_context(n)))
        if self.review is not None and m.refdes and "review" not in topics:
            sections.append(("design_review_for_parts", "tasarım kontrolü (parçalar)",
                             lambda: ({"parts": list(m.refdes), "items": self.review_for_parts(m.refdes)}
                                      if self.review_for_parts(m.refdes) else None)))
        for t in topics:
            sections.append(("topics", t, lambda t=t, m=m: {"topic": t, **self.topic_context(t, m)}))
        used = estimate_tokens(ctx, chars_per_token)
        for key, label, build in sections:
            item = build()
            if item is None or item == []:
                continue
            size = estimate_tokens(item, chars_per_token)
            if used + size > budget_tokens and key == "components" and "datasheet" in item:
                item.pop("datasheet")   # önce datasheet'ten vazgeç, bağlantılar kalsın
                size = estimate_tokens(item, chars_per_token)
            if used + size > budget_tokens and key != "components":
                # Önce parçaların datasheet'lerinden vazgeç (bağlantılar, yollar ve blok bilgisi kalsın).
                for comp in ctx.get("components", []):
                    if "datasheet" in comp and used + size > budget_tokens:
                        before = estimate_tokens(comp, chars_per_token)
                        comp.pop("datasheet")
                        used -= before - estimate_tokens(comp, chars_per_token)
            if used + size > budget_tokens:
                omitted.append(label)
                continue
            ctx.setdefault(key, []).append(item)
            used += size
        if omitted:
            ctx["omitted_for_size"] = omitted
        return ctx, omitted

    # --- cevap denetimi --------------------------------------------------------------

    def unknown_refdes(self, text: str) -> list[str]:
        """Cevapta geçen, kartın refdes önekleriyle başlayan ama kartta olmayan adlar."""
        nets_upper = {net_short(n).upper() for n in self.net_members}
        out = []
        special = self._special_spans(text)
        for match in _REFDES_STRICT.finditer(text or ""):
            if any(s <= match.start() < e for (s, e), _ in special):
                continue
            letters, digits = match.groups()
            token = (letters + digits).upper()
            if (letters.upper() in self.prefixes and letters.isupper() and token not in self.upper
                    and token not in self.review_index and token not in self.blocks and token not in nets_upper and not _BLOCK.match(token)):
                _add(out, token)
        return sorted(out, key=natural_key)


@dataclass
class ChatTurn:
    question: str
    answer: str
    mentions: Mentions
    warnings: list[str] = field(default_factory=list)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class ChatSession:
    """Soru geçmişini tutar; her soru için bağlamı kurar, modele sorar, cevabı denetler."""

    def __init__(self, knowledge: BoardKnowledge, chars_per_token: float = 3.0) -> None:
        self.knowledge = knowledge
        self.chars_per_token = chars_per_token
        self.turns: list[ChatTurn] = []
        self.focus: Mentions | None = None

    def mentions_for(self, question: str) -> Mentions:
        m = self.knowledge.find_mentions(question)
        # "Görevi ne?" gibi devam soruları: yeni bir parça/net/blok yoksa ve soru kartın geneline
        # ("kartın…", "tüm…") değilse önceki sorununkiler kullanılır.
        board_wide = _has_word(fold(question), "kart") or _has_word(fold(question), "tum")
        prev = self.focus if self.focus is not None else (self.turns[-1].mentions if self.turns else None)
        if not (m.refdes or m.nets or m.blocks or m.not_found or m.review_items) and not board_wide:
            if prev is not None and (prev.refdes or prev.nets or prev.blocks or prev.review_items):
                m.refdes, m.nets, m.blocks = list(prev.refdes), list(prev.nets), list(prev.blocks)
                m.review_items, m.inherited = list(prev.review_items), True
        elif (prev is not None and prev.review_items and not m.review_items and not (m.nets or m.blocks)
              and not board_wide):
            # Bulguya itiraz / devam ("bence uygun, R5 var"): kayıt bağlamda kalır, yeni parçalar eklenir.
            m.review_items, m.inherited = list(prev.review_items), True
            for r in prev.refdes:
                if len(m.refdes) < MAX_COMPONENTS:
                    _add(m.refdes, r)
        return m

    def focus_review_item(self, item_id: str) -> bool:
        """Tasarım kontrolünden "Soru-cevapta aç": sonraki devam soruları bu kayda dayanır."""
        if item_id.upper() not in self.knowledge.review_index:
            return False
        m = Mentions(review_items=[item_id.upper()])
        self.knowledge.add_review_refs(m)
        self.focus = m          # önceki konudan değil, bu kayıttan devam edilsin
        return True

    def messages_for(self, question: str, context_window: int) -> tuple[list[dict], Mentions, list[str]]:
        m = self.mentions_for(question)
        history = [(t.question, t.answer[:3000]) for t in self.turns[-HISTORY_TURNS:]]
        history_tokens = sum(len(q) + len(a) for q, a in history) / self.chars_per_token
        budget = max(4000, min(int(context_window * 0.5), 60000) - int(history_tokens) - 2000)
        ctx, omitted = self.knowledge.build_context(m, budget, self.chars_per_token)
        return chat_messages(history, question, ctx), m, omitted

    def ask(self, question: str, client, context_window: int, max_tokens: int | None = None) -> ChatTurn:
        question = question.strip()
        messages, m, omitted = self.messages_for(question, context_window)
        result = client.chat(messages, json_mode=False, max_tokens=max_tokens)
        answer = (result.content or "").strip() or "(Model boş cevap döndürdü.)"
        warnings = []
        if result.truncated:
            warnings.append("Cevap uzunluk sınırında kesildi; soruyu daraltın.")
        if omitted:
            warnings.append("Bağlam sınırı nedeniyle modele verilmeyenler: " + ", ".join(omitted) + ".")
        # Sorulan ama kartta olmayan refdes'in cevapta geçmesi ("U12 bu kartta yok") hata değildir.
        unknown = [u for u in self.knowledge.unknown_refdes(answer) if u not in m.not_found]
        if unknown:
            warnings.append("Cevapta kartta olmayan refdes geçiyor: " + ", ".join(unknown)
                            + ". Bu kısım yanlış olabilir.")
        turn = ChatTurn(question, answer, m, warnings, result.prompt_tokens, result.completion_tokens)
        self.turns.append(turn)
        self.focus = None
        return turn

    def clear(self) -> None:
        self.turns.clear()
        self.focus = None

    def transcript_markdown(self) -> str:
        lines = [f"# {self.knowledge.name}: soru-cevap", ""]
        for t in self.turns:
            lines += [f"**Soru:** {t.question}", "", t.answer, ""]
            lines += [f"> ⚠ {w}" for w in t.warnings]
            lines += [f"*Kullanılan veri: {t.mentions.describe()}*", "", "---", ""]
        return "\n".join(lines)


def _same_board(doc: dict, board) -> bool:
    h = doc.get("meta", {}).get("netlist_hash")
    return bool(h) and h == getattr(board.netlist, "sha256", None)


def _add(items: list, value) -> None:
    if value not in items:
        items.append(value)


def _has_word(folded: str, word: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(word), folded) is not None
