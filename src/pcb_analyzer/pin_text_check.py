"""Pin açıklamalarında geçen refdes o pinin bağlantısında var mı? (kullanıcı bildirimi, 2026-11-29)

Model, U4102 önekli bir çekme direncini pin açıklamasına "R4102" diye yazdı. Kartta başka bir R4102 olduğu için
"kartta olmayan refdes" kontrolüne takılmadı ve iki parça birbirine karıştı. Bağlantı verisini kod üretir
(SPEC 4, CLAUDE.md); modelin serbest metinde andığı parça, o pinin net'inde ya da net'ten seri pasifler üzerinden
(bobin/ferrit/0 Ω/direnç, en fazla ``MAX_HOPS`` adım) ulaşılan parçalar arasında olmalıdır.
Ray net'lerinde (GND, 3V3…) kontrol yapılmaz: rayda neredeyse bütün kart vardır.
"""
from __future__ import annotations

import re

MAX_HOPS = 3
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_]*\d[A-Za-z0-9_]*")


def mentioned_refdes(text: str | None, board_refdes) -> list[str]:
    """Metinde geçen, kartta var olan refdes'ler (sırayla, tekrarsız). "U4102.2", "U4102'ye" de bulunur."""
    if not isinstance(text, str):
        return []
    out = []
    for tok in _TOKEN.findall(text):
        if tok in board_refdes and tok not in out:
            out.append(tok)
    return out


def pin_neighbourhood(board, refdes: str, pin: str, rail_nets) -> tuple[str, set[str]] | None:
    """(net, izin verilen refdes'ler). Pin bağlı değilse ya da raydaysa None (kontrol yapılmaz)."""
    from .payload import series_kind
    nl = board.netlist
    comp = nl.components.get(refdes)
    net = next((p.net for p in comp.pins if p.pin == pin), None) if comp else None
    if not net or net in rail_nets or net not in nl.nets:
        return None
    allowed = {refdes}
    seen_nets, frontier = {net}, [net]
    for _hop in range(MAX_HOPS + 1):
        nxt = []
        for cur in frontier:
            for r, _p in nl.nets[cur].members:
                allowed.add(r)
                if series_kind(board, r) is None:
                    continue
                other = next((q.net for q in nl.components[r].pins if q.net and q.net != cur), None)
                if other and other not in seen_nets and other not in rail_nets and other in nl.nets:
                    seen_nets.add(other)
                    nxt.append(other)
        frontier = nxt
        if not frontier:
            break
    return net, allowed


def wrong_mentions(text: str | None, near: tuple[str, set[str]] | None, board_refdes) -> list[str]:
    """Metinde geçen ama bu pinin bağlantısında olmayan refdes'ler."""
    if near is None:
        return []
    return [r for r in mentioned_refdes(text, board_refdes) if r not in near[1]]


def direct_parts(board, net: str, refdes: str) -> list[str]:
    """Hata mesajı için: net'teki diğer parçalar."""
    from .text import natural_key
    return sorted({r for r, _p in board.netlist.nets[net].members if r != refdes}, key=natural_key)


def warning_text(bad: list[str], net: str, parts: list[str]) -> str:
    shown = ", ".join(parts[:8]) + (f" (+{len(parts) - 8})" if len(parts) > 8 else "")
    return (f"Kod kontrolü: metinde geçen {', '.join(bad)} bu pinin bağlantısında yok "
            f"(net {net}: {shown or 'başka parça yok'}); refdes yanlış yazılmış olabilir, board_connection esas alınmalı.")
