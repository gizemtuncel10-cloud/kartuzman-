"""Parça sınıflandırma: entegre / pasif / konnektör / test noktası (SPEC 5 Adım 1.4).

Gerçek netlist'te entegrelerin ``type`` alanı yok (SPEC 4.1); bu yüzden sıra:
  1. ``type`` alanı (TestPoint, Connector, pasif türleri, diğer türler -> entegre)
  2. refdes öneki (TP, J/P/CN, R/C/L/FB/D ...)
  2b. tür tamamlamada modelin bildirdiği sınıf (tür pasif/ayrık listelerinde tanınmıyorsa)
  3. ayrık parça (transistör, kristal, sigorta, röle, LED, direnç dizisi…: tür veya önek) ve hiç
     bağlantısı olmayan parça (fiducial, montaj deliği) -> "ayrık", entegre sayılmaz
  4. datasheet'i bulunan parça -> entegre
  5. hiçbiri değilse -> entegre (pasif listesinde olmayan her şey)
"""
from __future__ import annotations

from dataclasses import dataclass

from ..config import Patterns
from ..text import norm_token, refdes_prefix
from .loader import Component

IC = "ic"
PASSIVE = "passive"
DISCRETE = "discrete"
CONNECTOR = "connector"
TEST_POINT = "test_point"

CATEGORY_LABELS = {IC: "Entegre", PASSIVE: "Pasif", DISCRETE: "Ayrık parça", CONNECTOR: "Konnektör",
                   TEST_POINT: "Test noktası"}

_TEST_POINT_TYPES = {"testpoint", "tp"}
_CONNECTOR_TYPES = {"connector", "header", "socket"}
# Tür tamamlamada modelin bildirdiği sınıf -> kategori (mekanik parça ayrık sayılır, entegre değildir).
_HINTS = {"ic": IC, "passive": PASSIVE, "discrete": DISCRETE, "connector": CONNECTOR, "test_point": TEST_POINT,
          "mechanical": DISCRETE}


@dataclass(frozen=True)
class Classification:
    category: str
    reason: str  # Türkçe kısa gerekçe (arayüz ve belirsizlik listesi için)


def classify_component(comp: Component, patterns: Patterns, has_datasheet: bool) -> Classification:
    passive_types = {norm_token(t) for t in patterns.passive_types}
    type_token = norm_token(comp.type) if comp.type else ""
    prefix = refdes_prefix(comp.refdes)
    tp_prefixes = {p.upper() for p in patterns.test_point_prefixes}
    conn_prefixes = {p.upper() for p in patterns.connector_prefixes}
    passive_prefixes = {p.upper() for p in patterns.passive_prefixes}
    discrete_types = {norm_token(t) for t in patterns.discrete_types}
    discrete_prefixes = {p.upper() for p in patterns.discrete_prefixes}

    if type_token:
        if type_token in _TEST_POINT_TYPES:
            return Classification(TEST_POINT, f"tür: {comp.type}")
        if type_token in _CONNECTOR_TYPES:
            return Classification(CONNECTOR, f"tür: {comp.type}")
        if type_token in passive_types:
            return Classification(PASSIVE, f"tür: {comp.type}")
    if prefix in tp_prefixes:
        return Classification(TEST_POINT, f"refdes öneki: {prefix}")
    if prefix in conn_prefixes:
        return Classification(CONNECTOR, f"refdes öneki: {prefix}")
    if type_token and type_token in discrete_types:
        return Classification(DISCRETE, f"tür: {comp.type}")
    hint = _HINTS.get(comp.category_hint or "")
    if hint and type_token and type_token not in discrete_types:
        return Classification(hint, f"tür: {comp.type} (yapay zekâ sınıfı: {CATEGORY_LABELS[hint].lower()})")
    if not type_token and prefix in discrete_prefixes:
        return Classification(DISCRETE, f"refdes öneki: {prefix}")
    if not any(p.net for p in comp.pins):
        return Classification(DISCRETE, "bağlantısı yok (fiducial, montaj deliği…)")
    if has_datasheet:
        return Classification(IC, "datasheet'i var")
    if type_token:
        return Classification(IC, f"tür: {comp.type}")
    if prefix in passive_prefixes:
        return Classification(PASSIVE, f"refdes öneki: {prefix}")
    return Classification(IC, "pasif listesinde değil")
