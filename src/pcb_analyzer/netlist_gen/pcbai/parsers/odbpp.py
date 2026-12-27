"""ODB++ parser — bağımlılıksız, offline.

ODB++ bir dizin/arşiv yapısıdır. Bağlantı iki kaynaktan birleştirilerek çıkar:

1. **eda/data** (birincil, zengin): ``NET <isim>`` kayıtları sıralıdır; net
   numarası = sıra. Komponent katmanlarındaki TOP kayıtları bu numaraya işaret
   eder. FPGA/DSP gibi binlerce netli kartlarda asıl doğru kaynak budur.

2. **layers/comp_*_top|bot/components**: ``CMP`` kaydı refdes+parça verir,
   altındaki ``TOP`` kayıtları pin→net numarası eşler::

       # CMP 12
       CMP 3 1.20 4.56 270 N U1 XC7K325T-2FFG900C ;0=1
       TOP 0 1.18 4.50 270 N 152 0 A1
       TOP 1 ...                      ↑net_num      ↑pin adı

3. **cadnet/netlist** (yedek): eski best-effort yol; eda/data yoksa kullanılır.

Dosyalar tek tek sıkıştırılmış olabilir (``.gz`` desteklenir; eski ``.Z``/LZW
stdlib ile açılamaz → uyarı verilir).
"""
from __future__ import annotations

import gzip
import os
import re
import tarfile
import zlib

from ..model import Board, Pin


def is_odbpp_dir(path: str) -> bool:
    if not os.path.isdir(path):
        return False
    has_matrix = os.path.exists(os.path.join(path, "matrix", "matrix"))
    has_steps = os.path.isdir(os.path.join(path, "steps"))
    return has_matrix or has_steps


def is_odbpp_archive(filename: str) -> bool:
    return filename.lower().endswith((".tgz", ".tar.gz", ".tar"))


# ---------------------------------------------------------------- dosya okuma
def _read_maybe_compressed(path: str) -> str | None:
    """Dosyayı düz ya da .gz olarak oku; .Z (LZW) açılamaz → None."""
    for candidate in (path, path + ".gz"):
        if os.path.exists(candidate):
            try:
                # İmza BAYT olarak okunur: metin olarak çözülünce 0x8B geçersiz
                # UTF-8 olup '�' oluyordu. Kodlama açıkça UTF-8 — verilmezse
                # Windows yerel kod sayfası (Türkçe: cp1254) kullanılıyordu.
                with open(candidate, "rb") as fh:
                    raw = fh.read()
                if raw[:2] == b"\x1f\x8b":       # gzip (uzantılı ya da uzantısız)
                    raw = gzip.decompress(raw)
                elif raw[:2] == b"\x1f\x9d":     # .Z (LZW) — offline açılamaz
                    continue
                return raw.decode("utf-8", errors="replace")
            except (OSError, EOFError, zlib.error):   # bozuk gzip akışı
                continue
    return None


def _find_files(root: str, basename: str) -> list[str]:
    out = []
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if f == basename or f == basename + ".gz":
                full = os.path.join(dirpath, f)
                out.append(full[:-3] if full.endswith(".gz") else full)
    return sorted(set(out))


# ---------------------------------------------------------------- eda/data
_NET_REC = re.compile(r"^NET\s+(\S+)", re.M)


def _parse_eda_data(text: str) -> list[str]:
    """eda/data içinden sıralı net adlarını çıkar (sıra = net numarası)."""
    return [m.group(1).strip(";") for m in _NET_REC.finditer(text)]


def _parse_components_layer(text: str, nets: list[str], board: Board) -> int:
    """components dosyası: CMP (refdes/parça) + TOP (pin→net_num) kayıtları.
    Eklenen pin sayısını döndürür."""
    added = 0
    cur_ref: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";", "&")):
            continue
        if line.startswith(("UNITS", "U ")):
            continue
        tok = line.split()
        if tok[0] == "CMP" and len(tok) >= 7:
            # CMP <pkg> <x> <y> <rot> <mirror> <refdes> <part> [;attrs]
            cur_ref = tok[6]
            comp = board.get_or_create_component(cur_ref)
            if len(tok) >= 8 and tok[7] not in (";", ""):
                part = tok[7].rstrip(";")
                if part and part != "''":
                    # ODB++ CMP alanı MALZEME BİLGİSİ DEĞİLDİR: çoğu zaman
                    # paket/kütüphane adıdır ve BOM'daki parça numarasıyla
                    # çelişir. Bu yüzden part_number'a yazılmaz; yalnız
                    # extra'da saklanır (BOM yoksa pipeline geri yükler).
                    comp.extra.setdefault("odb_part", part)
            continue
        if tok[0] == "TOP" and cur_ref and len(tok) >= 8:
            # TOP <idx> <x> <y> <rot> <mirror> <net_num> <subnet> <pin_adı>
            try:
                net_num = int(tok[6])
            except ValueError:
                continue
            pin_name = tok[8] if len(tok) > 8 else tok[1]
            if 0 <= net_num < len(nets):
                net_name = nets[net_num]
                net = board.get_or_create_net(net_name)
                net.add(cur_ref, pin_name)
                comp = board.get_or_create_component(cur_ref)
                if not any(p.pin == pin_name for p in comp.pins):
                    comp.pins.append(Pin(refdes=cur_ref, pin=pin_name, net=net_name))
                    added += 1
    return added


# ---------------------------------------------------------------- cadnet (yedek)
def _parse_cadnet(text: str, board: Board) -> None:
    """ODB++ cadnet netlist: '$<idx> <isim>' net tanımları (best-effort yedek)."""
    current_net = None
    net_idx = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("$"):
            parts = line[1:].split()
            current_net = parts[1] if len(parts) > 1 else f"NET{net_idx}"
            net_idx += 1
            board.get_or_create_net(current_net)
            continue
        for refdes, pin in re.findall(r"\b([A-Za-z][A-Za-z0-9_]*)[.\-]([A-Za-z0-9]+)\b", line):
            if current_net:
                net = board.get_or_create_net(current_net)
                net.add(refdes, pin)
                comp = board.get_or_create_component(refdes)
                if not any(p.pin == pin for p in comp.pins):
                    comp.pins.append(Pin(refdes=refdes, pin=pin, net=current_net))


# ---------------------------------------------------------------- giriş noktaları
def parse_dir(path: str, board_name: str = "board") -> Board:
    board = Board(name=board_name)

    # 1) birincil yol: eda/data + components katmanları
    eda_files = [f for f in _find_files(path, "data")
                 if os.path.basename(os.path.dirname(f)) == "eda"]
    comp_files = _find_files(path, "components")
    pins_added = 0
    if eda_files:
        nets: list[str] = []
        for ef in eda_files:
            text = _read_maybe_compressed(ef)
            if text:
                nets = _parse_eda_data(text)
                if nets:
                    break
        if nets:
            for cf in comp_files:
                text = _read_maybe_compressed(cf)
                if text:
                    pins_added += _parse_components_layer(text, nets, board)
            if pins_added:
                board.warnings.append(
                    f"ODB++: eda/data'dan {len(nets)} net, komponent "
                    f"katmanlarından {pins_added} pin bağlantısı okundu")

    # 2) yedek: cadnet netlist (eda yolu sonuç vermediyse veya ek olarak)
    if not pins_added:
        found = False
        for nf in _find_files(path, "netlist"):
            if os.sep + "cadnet" not in nf + os.sep:
                continue
            text = _read_maybe_compressed(nf)
            if text:
                _parse_cadnet(text, board)
                found = True
        if not found and not board.nets:
            board.warnings.append(f"ODB++ '{path}': okunabilir netlist bulunamadı")

    # sıkıştırılmış .Z dosyaları uyarısı
    for dirpath, _dirs, files in os.walk(path):
        if any(f.endswith(".Z") for f in files):
            board.warnings.append(
                "ODB++: '.Z' (LZW) sıkıştırılmış dosyalar var; bunlar offline "
                "açılamıyor. Mümkünse 'uncompress' edilmiş ODB++ verin.")
            break
    return board


def parse_archive(filename: str, data: bytes, board_name: str = "board") -> Board:
    import io
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        mode = "r:gz" if filename.lower().endswith((".tgz", ".tar.gz")) else "r:"
        with tarfile.open(fileobj=io.BytesIO(data), mode=mode) as tf:
            _safe_extract(tf, tmp)
        entries = [os.path.join(tmp, e) for e in os.listdir(tmp)]
        dirs = [e for e in entries if os.path.isdir(e)]
        root = dirs[0] if len(dirs) == 1 else tmp
        return parse_dir(root, board_name)


def _safe_extract(tf: tarfile.TarFile, dest: str) -> None:
    dest_abs = os.path.abspath(dest)
    for member in tf.getmembers():
        # Yalnız düz dosya ve klasör: bağlantı (symlink/hardlink) hedef
        # klasörün DIŞINI gösterebilir, aygıt dosyası anlamsızdır.
        if not (member.isfile() or member.isdir()):
            continue
        target = os.path.abspath(os.path.join(dest, member.name))
        if not target.startswith(dest_abs + os.sep) and target != dest_abs:
            continue  # path traversal koruması
        if hasattr(tarfile, "data_filter"):   # Python ≥ 3.12 (ve 3.8+ yamaları)
            tf.extract(member, dest, filter="data")
        else:
            tf.extract(member, dest)
