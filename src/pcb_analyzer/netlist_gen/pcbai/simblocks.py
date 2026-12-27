"""Simülasyona hazır analog bloklar — LTspice-Sim-Generator (``ltsim``) girdisi.

``circuits[]`` tasarımcının sayfa/net-adı gruplamasıdır: gerçek kartlarda tek
bir sayfa yüzlerce parça taşır ve op-amp'in geri besleme direnci çoğu zaman
hiçbir bloğa girmez. ``ltsim`` blok seçimini ``circuits[]``'ten yapar, analiz
direktifini ``block_type``'tan seçer (``amplifier``/``filter``/``buffer`` →
``.ac``, ``comparator``/``switch`` → ``.tran``) ve rail gerilimini
``details.power_rails``'ten okur. Bu modül, op-amp ve transistör analizinin
bulduğu **her katı** bu sözleşmeye uyan ayrı bir bloğa çevirir:

* üyeler: aktif eleman + analizin bulduğu geri besleme/giriş/bölücü
  elemanları + katın sinyal netlerine (güç/toprak hariç) değen pasifler
  — yani simülatöre verildiğinde katın kendisi eksiksiz kesilir;
* ``block_type``: kat yapılandırmasından, ``ltsim``'in tanıdığı sözcükle;
* ``details``: ``funcblocks.block_facts`` (entegreler, roller, güç rail’leri)
  + ``details.stage`` (yapılandırma, kazanç, kesim frekansı, kanıt).

Kat bulunamayan (pin adı olmayan) cihazdan blok üretilmez — uydurma yok.
Bloklar ``source: "analog-stage"`` taşır, her analizde silinip yeniden
kurulur; JSON'dan geri yüklenen kartta çift kayıt oluşmaz.
"""
from __future__ import annotations

from . import funcblocks as funcblocks_mod
from .model import Board, Circuit

SOURCE = "analog-stage"

#: op-amp kat yapılandırması → ``ltsim`` block_type sözcüğü
_OPAMP_BLOCK_TYPE = {
    "voltage_follower": "buffer",
    "inverting_amp": "amplifier",
    "non_inverting_amp": "amplifier",
    "summing_amp": "amplifier",
    "difference_amp": "amplifier",
    "transimpedance": "amplifier",
    "integrator": "filter",
    "active_low_pass": "filter",
    "schmitt_trigger": "comparator",
    "comparator": "comparator",
}

#: Katın sinyalinin girdiği uç (analizin pin netleri arasından) — buradan
#: geriye yürünerek bloğun gerçek giriş netleri bulunur (``_entry_nets``)
_INVERTING_INPUT = {"inverting_amp", "summing_amp", "integrator",
                    "active_low_pass", "transimpedance"}


def _opamp_start(ch: dict) -> list[str]:
    nets = ch.get("nets") or {}
    sources = [ch.get("source_net")] + list(ch.get("source_nets") or [])
    sources = [n for n in sources if n]
    config = ch.get("config")
    if config in _INVERTING_INPUT:
        return sources or [nets.get("in_n")]
    if config == "difference_amp":
        return sources + [nets.get("in_p")]
    if config in ("comparator", "schmitt_trigger"):
        return [nets.get("in_p"), nets.get("in_n")]
    return [nets.get("in_p")]          # evirmeyen yükselteç / izleyici


#: transistör kat yapılandırması → ``ltsim`` block_type sözcüğü
_TRANSISTOR_BLOCK_TYPE = {
    "low_side_switch": "switch",
    "high_side_switch": "switch",
    "level_shifter": "level_shift",
    "common_emitter_amp": "amplifier",
    "emitter_follower": "buffer",
}

# kata komşu sayılan iki uçlu elemanlar (sinyal netinden bloğa katılır)
_PASSIVE_TYPES = {"Resistor", "Capacitor", "Inductor", "FerriteBead",
                  "Diode", "LED"}


def _refs(elements: dict) -> list[str]:
    """Analizin ``elements`` sözlüğündeki "R5 (10k)" metinlerinden refdes'ler."""
    out = []
    for items in (elements or {}).values():
        for item in items or []:
            ref = str(item).split(" ")[0]
            if ref and ref not in out:
                out.append(ref)
    return out


def _members(board: Board, core: str, extra: list[str], signal_nets) -> list[str]:
    skip = {n for n, net in board.nets.items()
            if net.net_class in ("power", "ground")}
    members = [core]
    for ref in extra:
        if ref in board.components and ref not in members:
            members.append(ref)
    for name in signal_nets:
        net = board.nets.get(name) if name else None
        if net is None or name in skip:
            continue
        for ref, _pin in net.connections:
            comp = board.components.get(ref)
            if (comp is None or ref in members or comp.type not in _PASSIVE_TYPES
                    or len(comp.connected_nets()) > 2):
                continue
            members.append(ref)
    return members


def _add_bias(board: Board, members: list[str], nets: dict) -> None:
    """Aynı entegrenin DİĞER kanalının girişini DC'de tanımlayan pasifler.

    Entegre bloğa bütün olarak girer; diğer kanalın IN+/IN− uçları bloğun
    sınırına düşer ve simülatör onları da giriş portu sanıp sürer (iki
    girişin aynı AC ile sürülmesi ölçümü bozar). O uçları bir rail’e ya da
    toprağa bağlayan bölücü/bias dirençleri bloğa katılınca uçlar içeride
    kalır; diğer kanalın sinyal yolu (başka katlara giden pasifler) katılmaz.
    """
    rails = {n for n, net in board.nets.items()
             if net.net_class in ("power", "ground")}
    for key in ("in_p", "in_n"):
        net = board.nets.get(nets.get(key) or "")
        if net is None or net.name in rails:
            continue
        for ref, _pin in net.connections:
            comp = board.components.get(ref)
            if (comp is None or ref in members or comp.type not in _PASSIVE_TYPES
                    or len(comp.connected_nets()) != 2):
                continue
            if set(comp.connected_nets()) - {net.name} <= rails:
                members.append(ref)


def _entry_nets(board: Board, members: list[str], start, stop=()) -> list[str]:
    """Katın sinyalinin bloğa DIŞARIDAN girdiği netler.

    Analiz katın girişini op-amp pininde bulur (IN+ = ``IN_F``); oysa sinyal
    çoğu zaman bir giriş süzgecinden (``SENSOR_IN`` → R1 → ``IN_F``) gelir ve
    simülatörün sürmesi gereken uç ``SENSOR_IN``'dir. Girişten başlayıp
    bloğun pasifleri üzerinden (güç/toprağa geçmeden) geriye yüründüğünde
    blok dışına da bağlanan ilk netler giriş uçlarıdır.
    """
    skip = {n for n, net in board.nets.items()
            if net.net_class in ("power", "ground")} | {n for n in stop if n}
    member_set = set(members)
    seen, queue, entries = set(), [n for n in start if n and n not in skip], []
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        net = board.nets.get(name)
        if net is None:
            continue
        refs = {r for r, _ in net.connections}
        if refs - member_set:
            entries.append(name)
        for ref in refs & member_set:
            comp = board.components.get(ref)
            if comp is None or comp.type not in _PASSIVE_TYPES:
                continue
            for other in comp.connected_nets():
                if other not in seen and other not in skip:
                    queue.append(other)
    return sorted(entries)


def _mark_analog(board: Board, nets: list[str]) -> list[str]:
    """Sınıfı boş/genel ``signal`` olan giriş netlerini ``analog`` yapar.

    ``ltsim`` sınır netini sınıfına göre sürer: ``analog`` → küçük sinüs
    (+ ``.ac``'de AC 1); sınıfsız bir uç ise yüksek empedansla bırakılır ve
    katın girişi hiç uyarılmaz. Daha özgül bir sınıf (clock, i2c…) ezilmez.
    """
    marked = []
    for name in nets:
        net = board.nets.get(name)
        if net is not None and net.net_class in (None, "signal"):
            net.net_class = "analog"
            marked.append(name)
    return marked


def _nets_of(board: Board, members: list[str]) -> list[str]:
    nets: set[str] = set()
    for ref in members:
        comp = board.components.get(ref)
        if comp is not None:
            nets.update(comp.connected_nets())
    return sorted(nets)


def _opamp_blocks(board: Board) -> list[Circuit]:
    out = []
    for dev in (board.analysis.get("opamps") or {}).get("devices", []):
        for ch in dev.get("channels", []):
            block_type = _OPAMP_BLOCK_TYPE.get(ch.get("config"))
            if block_type is None:
                continue
            nets = ch.get("nets") or {}
            signal = [nets.get("in_p"), nets.get("in_n"), nets.get("out")]
            signal += [ch.get("source_net")] + list(ch.get("source_nets") or [])
            members = _members(board, dev["refdes"], _refs(ch.get("elements")),
                               signal)
            for other in dev.get("channels", []):
                if other is not ch:
                    _add_bias(board, members, other.get("nets") or {})
            gain = (ch.get("gain") or {}).get("v_per_v")
            numbers = []
            if gain is not None:
                numbers.append(f"kazanç ×{gain:g}")
            if ch.get("cutoff_hz"):
                numbers.append(f"fc {ch['cutoff_hz']:g} Hz")
            if ch.get("reference_v") is not None:
                numbers.append(f"eşik {ch['reference_v']:g} V")
            entries = _entry_nets(board, members, _opamp_start(ch),
                                  stop=[nets.get("out")])
            stage = {
                "name": ch["name"],
                "kind": dev.get("kind"), "device": dev["refdes"],
                "part": dev.get("part"), "channel": ch.get("channel"),
                "config": ch.get("config"), "label": ch.get("label"),
                "nets": nets,
                "input_nets": entries,
                "output_net": nets.get("out"),
            }
            for key in ("gain", "cutoff_hz", "reference_v", "time_constant_s",
                        "unity_gain_hz", "transimpedance_ohm", "input_gains",
                        "evidence"):
                if ch.get(key) is not None:
                    stage[key] = ch[key]
            out.append(_circuit(
                board, f"Analog · {ch['name']} · {ch.get('label')}",
                block_type, members, stage, numbers, ch.get("evidence")))
    return out


def _transistor_blocks(board: Board) -> list[Circuit]:
    out = []
    for st in (board.analysis.get("transistors") or {}).get("stages", []):
        block_type = _TRANSISTOR_BLOCK_TYPE.get(st.get("config"))
        if block_type is None:
            continue
        terms = st.get("terminals") or {}
        signal = [(terms.get(k) or {}).get("net") for k in ("ctrl", "load", "com")]
        members = _members(board, st["refdes"], _refs(st.get("elements")), signal)
        entries = _entry_nets(board, members, signal[:1], stop=signal[1:])
        stage = {
            "name": st["refdes"],
            "kind": "transistor", "device": st["refdes"], "part": st.get("part"),
            "technology": st.get("technology"), "polarity": st.get("polarity"),
            "config": st.get("config"), "label": st.get("label"),
            "terminals": terms,
            "input_nets": entries,
            "output_net": signal[1],
        }
        for key in ("gain", "evidence"):
            if st.get(key) is not None:
                stage[key] = st[key]
        out.append(_circuit(
            board, f"Analog · {st['refdes']} · {st.get('label')}",
            block_type, members, stage, [], st.get("evidence")))
    return out


def _circuit(board: Board, name: str, block_type: str, members: list[str],
             stage: dict, numbers: list[str], evidence) -> Circuit:
    circ = Circuit(name=name, members=members, nets=_nets_of(board, members),
                   source=SOURCE, block_type=block_type)
    circ.summary = stage.get("label") + (
        f" ({', '.join(numbers)})" if numbers else "") + \
        f" — {len(members)} parça, simülasyona hazır kat"
    circ.evidence = evidence or stage.get("label")
    details = funcblocks_mod.block_facts(board, circ)
    details["stage"] = stage
    circ.details = details
    return circ


#: zincirde bunlardan biri varsa zincir anahtarlayan sayılır (``.tran``)
_SWITCHING = ("switch", "level_shift", "comparator")


def _chain_blocks(board: Board, stages: list[Circuit]) -> list[Circuit]:
    """Birbirini süren katları tek blokta birleştirir.

    Bir katın girişi başka bir katın çıkışıysa (U1A çıkışı → U1B karşılaştırıcı)
    ikinci kat tek başına simüle edilemez: girişini süren kat bloğun dışında
    kalır ya da (aynı entegrenin diğer kanalıysa) içeride ama girişsiz durur.
    Zincir bloğu bütün yolu kapsar; uyarım yalnız zincirin ilk girişine gider.
    """
    info = [c.details["stage"] for c in stages]
    links = []
    for i, a in enumerate(info):
        for j, b in enumerate(info):
            if i != j and a.get("output_net") and                     a["output_net"] in (b.get("input_nets") or []):
                links.append((i, j, a["output_net"]))
    parent = list(range(len(stages)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, j, _ in links:
        parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(stages)):
        groups.setdefault(find(i), []).append(i)

    out = []
    for idx in groups.values():
        if len(idx) < 2:
            continue
        # sinyal sırası: önce kimseden beslenmeyenler (Kahn; döngü varsa kalanlar)
        inner = [(i, j) for i, j, _ in links if i in idx and j in idx]
        order, pending = [], list(idx)
        while pending:
            ready = [k for k in pending
                     if not any(j == k and i in pending for i, j in inner)]
            nxt = ready[0] if ready else pending[0]
            order.append(nxt)
            pending.remove(nxt)
        members: list[str] = []
        for k in order:
            for ref in stages[k].members:
                if ref not in members:
                    members.append(ref)
        outputs = {info[k].get("output_net") for k in order}
        inputs = sorted({n for k in order for n in info[k].get("input_nets") or []
                         if n not in outputs})
        types = [stages[k].block_type for k in order]
        block_type = next((t for t in _SWITCHING if t in types), types[0])
        names = [info[k]["name"] for k in order]
        circ = Circuit(name="Analog zincir · " + " → ".join(names),
                       members=members, nets=_nets_of(board, members),
                       source=SOURCE, block_type=block_type)
        circ.summary = (" → ".join(f"{info[k]['name']}: {info[k]['label']}"
                                   for k in order)
                        + f" — {len(members)} parça, zincirin tamamı")
        circ.evidence = "; ".join(
            f"{info[i]['name']} çıkışı {net} → {info[j]['name']} girişi"
            for i, j, net in links if i in idx and j in idx)
        details = funcblocks_mod.block_facts(board, circ)
        details["chain"] = {"stages": names, "input_nets": inputs,
                            "output_nets": sorted(n for n in outputs if n)}
        circ.details = details
        out.append(circ)
    return out


def build_sim_blocks(board: Board) -> dict:
    """Analog katları ``circuits[]``'e ekler; özet ``board.analysis``'e yazılır.

    ``opamps`` ve ``transistors`` analizinden SONRA, ``funcblocks``'tan da
    sonra çağrılmalıdır (o adım her bloğun ``block_type``'ını yeniden yazar).
    """
    board.circuits = [c for c in board.circuits if c.source != SOURCE]
    blocks = _opamp_blocks(board) + _transistor_blocks(board)
    # Giriş netleri analog sınıfına alınır — ANAHTAR katlarınınki hariç:
    # transistör kapısı/bazı ``ltsim``'de kare dalgayla sürülür, sinüs değil
    marked: list[str] = []
    for circ in blocks:
        if circ.block_type in ("switch", "level_shift"):
            continue
        marked += _mark_analog(board, circ.details["stage"]["input_nets"])
    blocks += _chain_blocks(board, blocks)
    seen: set[str] = set()
    for circ in blocks:
        base, i = circ.name, 2
        while circ.name in seen:            # aynı adlı iki kat (çok nadir)
            circ.name = f"{base} ({i})"
            i += 1
        seen.add(circ.name)
    board.circuits.extend(blocks)
    counts: dict[str, int] = {}
    for circ in blocks:
        counts[circ.block_type] = counts.get(circ.block_type, 0) + 1
    result = {"source": SOURCE, "count": len(blocks), "by_type": counts,
              "analog_inputs": sorted(set(marked))}
    board.analysis["sim_blocks"] = result
    return result
