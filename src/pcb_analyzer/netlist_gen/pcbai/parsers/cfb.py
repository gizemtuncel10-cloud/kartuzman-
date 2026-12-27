"""Bağımlılıksız OLE2 / Compound File Binary (MS-CFB) okuyucu.

Altium ``.SchDoc`` / ``.PcbDoc`` / ``.SchLib`` dosyaları bu kapsayıcıdır:
içinde ``FileHeader``, ``Storage``, ``Additional`` ya da ``Components6/Data``
gibi AKIŞLAR vardır. Akış baytları diskte 512 baytlık sektörlere dağılmış
olabilir; ham dosyada kayıt aramak kaydı sektör sınırında bölebilir. Burada
FAT/MiniFAT zinciri izlenerek akışlar bütün olarak çıkarılır.

Kaynak: [MS-CFB] Compound File Binary File Format (Microsoft Open Specifications).
"""
from __future__ import annotations

import struct

IMZA = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_SON = 0xFFFFFFFE           # ENDOFCHAIN
_BOS = 0xFFFFFFFF           # FREESECT
_FAT_SEKTOR = 0xFFFFFFFD
_DIFAT_SEKTOR = 0xFFFFFFFC


class CFBHatasi(ValueError):
    pass


def cfb_mi(data: bytes) -> bool:
    return data[:8] == IMZA


class CFB:
    """``akislar()`` → {"Klasör/Akış": bayt}; ``oku("FileHeader")``."""

    def __init__(self, data: bytes):
        if not cfb_mi(data) or len(data) < 512:
            raise CFBHatasi("OLE2/CFB imzası yok")
        self.data = data
        (sektor_us, mini_us) = struct.unpack_from("<HH", data, 0x1E)
        self.ss = 1 << sektor_us
        self.mss = 1 << mini_us
        (n_dir, n_fat, ilk_dir, _tx, self.mini_sinir, ilk_mfat, n_mfat, ilk_difat, n_difat) = \
            struct.unpack_from("<IIIIIIIII", data, 0x28)
        # --- DIFAT: FAT sektörlerinin listesi (başlıkta 109 + zincir)
        difat = list(struct.unpack_from("<109I", data, 0x4C))
        s, sayac = ilk_difat, 0
        per = self.ss // 4 - 1
        while s not in (_SON, _BOS) and sayac < max(n_difat, 1) + 1024:
            blok = struct.unpack_from(f"<{per + 1}I", self._sektor(s))
            difat.extend(blok[:per])
            s = blok[per]
            sayac += 1
        fat_sektorleri = [x for x in difat if x not in (_BOS, _SON)][:n_fat or None]
        self.fat: list[int] = []
        for fs in fat_sektorleri:
            self.fat.extend(struct.unpack_from(f"<{self.ss // 4}I", self._sektor(fs)))
        # --- dizin
        dizin = self._zincir(ilk_dir)
        self.girdiler = []
        for i in range(len(dizin) // 128):
            e = dizin[i * 128:(i + 1) * 128]
            ad_uz = struct.unpack_from("<H", e, 0x40)[0]
            ad = e[:max(0, ad_uz - 2)].decode("utf-16-le", errors="replace")
            tip = e[0x42]
            sol, sag, cocuk = struct.unpack_from("<III", e, 0x44)
            baslangic = struct.unpack_from("<I", e, 0x74)[0]
            boyut = struct.unpack_from("<Q", e, 0x78)[0]
            if self.ss == 512:
                boyut &= 0xFFFFFFFF          # v3: üst 32 bit tanımsız
            self.girdiler.append({"ad": ad, "tip": tip, "sol": sol, "sag": sag, "cocuk": cocuk,
                                  "bas": baslangic, "boyut": boyut})
        if not self.girdiler:
            raise CFBHatasi("dizin boş")
        kok = self.girdiler[0]
        self.mini_akis = self._zincir(kok["bas"])[:kok["boyut"]] if kok["bas"] != _SON else b""
        self.minifat: list[int] = []
        if n_mfat and ilk_mfat not in (_SON, _BOS):
            mf = self._zincir(ilk_mfat)
            self.minifat = list(struct.unpack_from(f"<{len(mf) // 4}I", mf))
        self._yollar: dict[str, int] = {}
        self._gez(kok["cocuk"], "")

    # --- sektör erişimi
    def _sektor(self, n: int) -> bytes:
        bas = (n + 1) * self.ss
        if bas + self.ss > len(self.data) + self.ss:      # son sektör kısa olabilir
            raise CFBHatasi(f"sektör {n} dosya dışında")
        return self.data[bas:bas + self.ss].ljust(self.ss, b"\0")

    def _zincir(self, ilk: int) -> bytes:
        parca, s, gorulen = [], ilk, set()
        while s not in (_SON, _BOS) and s < len(self.fat) + 1:
            if s in gorulen:
                raise CFBHatasi("FAT döngüsü")
            gorulen.add(s)
            parca.append(self._sektor(s))
            if s >= len(self.fat):
                break
            s = self.fat[s]
        return b"".join(parca)

    def _mini_zincir(self, ilk: int, boyut: int) -> bytes:
        parca, s, gorulen = [], ilk, set()
        while s not in (_SON, _BOS) and s < len(self.minifat) and s not in gorulen:
            gorulen.add(s)
            parca.append(self.mini_akis[s * self.mss:(s + 1) * self.mss])
            s = self.minifat[s]
        return b"".join(parca)[:boyut]

    def _gez(self, i: int, onek: str, derinlik: int = 0) -> None:
        """Kırmızı-siyah ağaç: sol/sağ kardeşler, çocuk alt klasör."""
        yigin = [i]
        while yigin:
            j = yigin.pop()
            if j in (_BOS, _SON) or j >= len(self.girdiler) or derinlik > 64:
                continue
            e = self.girdiler[j]
            yigin += [e["sol"], e["sag"]]
            yol = onek + e["ad"]
            if e["tip"] == 2:
                self._yollar[yol] = j
            elif e["tip"] == 1:
                self._gez(e["cocuk"], yol + "/", derinlik + 1)

    # --- genel API
    def akislar(self) -> list[str]:
        return sorted(self._yollar)

    def oku(self, yol: str) -> bytes:
        j = self._yollar.get(yol)
        if j is None:
            # büyük/küçük harf duyarsız eşleşme
            j = next((v for k, v in self._yollar.items() if k.lower() == yol.lower()), None)
        if j is None:
            raise KeyError(yol)
        e = self.girdiler[j]
        if e["boyut"] < self.mini_sinir:
            return self._mini_zincir(e["bas"], e["boyut"])
        return self._zincir(e["bas"])[:e["boyut"]]
