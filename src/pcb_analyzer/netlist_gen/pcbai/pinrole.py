"""Entegre pin ROLLERİ — bir pine bağlı parçanın arızası entegreye ne yapar?

Arıza etki analizinin (``fault.py``) bilgi tabanı. Bir pinin rolü üç
kaynaktan okunur (güvenden aza):

1. Pin ADI — standart adlar üreticiden üreticiye pek değişmez: CP1/CP2
   (charge pump), BST/BOOT (bootstrap), FB/ADJ (geri besleme), GH/GL (gate
   sürücü), SS (yumuşak başlatma), RT (frekans), EN/SHDN, PGOOD/FAULT,
   A0/ADD0 (adres), SDA/SCL …
2. IC veritabanındaki pin GÖREVİ / notu ("Charge pump kondansatörü", "flying
   capacitor", "bootstrap" …) — adı standart dışı pinler için.
3. Bulunamazsa rol ``None`` — uydurulmaz.

Her rol için, o pine bağlı PASİF elemanın açık / kısa arızasının tipik
sonucu ``ROL_ETKI`` sözlüğündedir. Bunlar veri sayfalarının ortak davranışını
anlatan mühendislik kurallarıdır (geri besleme açık kalırsa regülatör
kontrolsüz kalır gibi); her bulguda kaynak ``kural`` olarak işaretlenir ve
güven düzeyi verilir — hesapla bulunan sonuçlardan (``hesap``) ayrı tutulur.
"""
from __future__ import annotations

import re

# (rol, Türkçe etiket, ad kalıbı) — sıra önemlidir: ilk eşleşen kazanır
_AD_KALIPLARI: list[tuple[str, str, re.Pattern]] = [
    ("charge_pump", "charge pump (uçan kondansatör) ucu",
     re.compile(r"^(CP[12HLP]?|CPH|CPL|CPP|CPN|C[12][+\-]|FLY\w*|CAP[+\-PN]?)$")),
    ("charge_pump_out", "charge pump çıkışı (VCP/VGH)",
     re.compile(r"^(VCP|VCPH|VGH|CPOUT|VPUMP|VDDP)$")),
    ("bootstrap", "bootstrap ucu",
     re.compile(r"^(BST\w*|BOOT\w*|CB\d?|VB[ABC]?|HB\d?)$")),
    ("gate_high", "üst MOSFET gate sürücü çıkışı",
     re.compile(r"^(G_?H[A-C\d]?(_[A-C\d])?|HG\d?|HO\d?|HDRV\w*|TG\d?|GATE_?H\w*|UG\d?|DH\d?)$")),
    ("gate_low", "alt MOSFET gate sürücü çıkışı",
     re.compile(r"^(G_?L[A-C\d]?(_[A-C\d])?|LG\d?|LO\d?|LDRV\w*|BG\d?|GATE_?L\w*|DL\d?)$")),
    ("gate", "MOSFET gate sürücü çıkışı",
     re.compile(r"^(GATE\d*|GDRV|DRV\d*|NGATE|PGATE|HGATE|LGATE|G\d?OUT)$")),
    ("switch_node", "anahtarlama (faz/SW) düğümü",
     re.compile(r"^(SW\d*|LX\d*|PH\d*|SH_?[A-C\d]?|HS\d?|PHASE\w*)$")),
    ("feedback", "geri besleme (FB/ADJ) girişi",
     re.compile(r"^(V?FB\w*|ADJ\w*|FBX|VOS|FBN|FBP|VSENSE|INV)$")),
    ("compensation", "kompanzasyon (COMP/VC/ITH) ucu",
     re.compile(r"^(COMP\w*|VC\d*|ITH\d*|EAO\w*|EA_?OUT)$")),
    ("soft_start", "yumuşak başlatma (SS) ucu",
     re.compile(r"^(SS\d?|SS_?TR|TR_?SS|SSTR|TRK|TRACK\w*)$")),
    ("timing", "frekans/zamanlama (RT/CT/TMR) ucu",
     re.compile(r"^(RT\d?|RT_?CLK|CT\d*|TMR\w*|TIMER\w*|FSW|FREQ\w*|ROSC|OSC)$")),
    ("enable", "etkinleştirme/kapatma (EN/SHDN/RUN) girişi",
     re.compile(r"^(N?EN\w*|N?SHDN\w*|SD|N?ON\w*|RUN\d*|INH\w*|N?STBY|"
                r"N?SLEEP|EN_?GATE|N?OE)$")),
    ("uvlo", "düşük/aşırı gerilim eşiği (UV/OV/UVLO) girişi",
     re.compile(r"^(UV\w*|OV\w*|UVLO\w*|OVLO\w*|VIN_?UV|EN_?UV)$")),
    ("fault_out", "durum/arıza çıkışı (FAULT/PGOOD/FLT)",
     re.compile(r"^(N?FAULT\w*|N?FLT\w*|PG\d*|PGOOD\w*|PWRGD\w*|N?OCTW|"
                r"N?ALERT\w*|N?INT\d?|N?INTR|N?IRQ\w*|STAT\w*|OK|N?PG)$")),
    ("reset", "reset girişi/çıkışı",
     re.compile(r"^(N?RST\w*|N?RESET\w*|MR|N?MR|POR\w*)$")),
    ("address", "adres seçim (strap) girişi",
     re.compile(r"^(A[0-2]|ADD[0-2]|ADDR\d*|ASEL\d*|AD[0-2]|SA[0-2])$")),
    ("i2c", "I2C hattı", re.compile(r"^(SDA\w*|SCL\w*)$")),
    ("current_sense", "akım algılama girişi",
     re.compile(r"^(SN\d+|SP\d+|ISNS\w*|ISENSE\w*|CS[+\-PN]\d*|SENSE[+\-PN]?|"
                r"SNS\w*|IS[+\-PN]|RSENSE\w*)$")),
    ("current_sense_out", "akım ölçüm çıkışı",
     re.compile(r"^(SO\d+|IOUT\w*|CSO\w*|IMON\w*)$")),
    ("reference", "referans (REF/VREF) ucu",
     re.compile(r"^(V?REF\w*|REFIN|REFOUT|BYP)$")),
    ("internal_ldo", "dahili regülatör/bias decoupling ucu",
     re.compile(r"^(INTVCC|DRVCC|EXTVCC|VREG\w*|DVDD|AVDD|GVDD|VDDA|LDO\w*|"
                r"VCC_?INT|VDRV|BIAS|V5V|V3P3)$")),
    ("supply", "besleme pini",
     re.compile(r"^(VCC\w*|VDD\w*|VIN\w*|PVDD\w*|PVIN\w*|V\+|VS|\+VS|VBAT\w*|"
                r"VM|VBB|VSUP\w*)$")),
    ("ground", "toprak pini",
     re.compile(r"^(GND\w*|AGND\w*|PGND\w*|DGND\w*|VSS\w*|V\-|\-VS|EP|PAD)$")),
    ("crystal", "kristal/osilatör ucu",
     re.compile(r"^(XI\w*|XO\w*|XTAL\w*|OSC_?IN|OSC_?OUT|X[12]|CLKIN)$")),
]

# görev/not metninden rol (adı standart dışı pinler için)
_METIN_KALIPLARI: list[tuple[str, re.Pattern]] = [
    # gerilim izleme/eşik girişi (TPS3808 SENSE gibi): adı "akım algılama"
    # sanılabilecek pinlerde görev metni kesin rolü verir
    ("uvlo", re.compile(r"gerilim\s+algıla|voltage\s+(?:sense|monitor|detect)|"
                        r"düşük\s+gerilim\s+kilit|undervoltage|\bUVLO\b", re.I)),
    ("charge_pump", re.compile(r"charge\s*pump|şarj pompa|uçan kondansat|flying", re.I)),
    ("bootstrap", re.compile(r"bootstrap", re.I)),
    ("feedback", re.compile(r"geri besleme|feedback", re.I)),
    ("soft_start", re.compile(r"yumuşak başlat|soft[\s-]*start", re.I)),
    ("compensation", re.compile(r"kompanzasyon|compensation", re.I)),
    ("timing", re.compile(r"frekans ayar|oscillator frequency|zamanlama direnci", re.I)),
    ("address", re.compile(r"adres seçim|address select|slave adres", re.I)),
    ("current_sense", re.compile(r"akım algıla|current sense|şönt", re.I)),
]

# Yalnız görevin İLK cümlesine (başlığına) bakılan kalıplar: "Kapatma
# (Shutdown) girişi", "Aktif-Düşük Reset Çıkışı". Uzun açıklamalarda bu
# kelimeler başka anlamda geçebilir ("shutdown akımı").
_BASLIK_KALIPLARI: list[tuple[str, re.Pattern]] = [
    ("enable", re.compile(r"kapatma|shutdown|etkinleştirme|enable", re.I)),
    ("reset", re.compile(r"\breset\b", re.I)),
    ("fault_out", re.compile(r"arıza\s+bildirim|fault|power[\s-]*good|güç\s+iyi", re.I)),
    ("reference", re.compile(r"referans|reference", re.I)),
]

# Adı birden çok anlama gelen roller: görev metni farklı bir rol söylüyorsa
# metin kazanır (SENSE: akım mı gerilim mi algılıyor?)
_BELIRSIZ = {"current_sense"}

ROL_ETIKET = {rol: etiket for rol, etiket, _ in _AD_KALIPLARI}

# Rol → bağlı pasifin arızasının tipik sonucu.
#   anahtar: (rol, eleman türü, mod) — eleman türü "C" / "R" / "D" / "*"
#   değer : (etki metni, önem, güven)
ROL_ETKI: dict[tuple[str, str, str], tuple[str, str, str]] = {
    ("charge_pump", "C", "acik"): (
        "charge pump kondansatörü eksik → pompa çalışmaz, pompa çıkış gerilimi "
        "oluşmaz → üst (high-side) MOSFET gate'leri sürülemez; çoğu sürücü bunu "
        "gate sürme düşük gerilimi (UVLO) olarak algılayıp FAULT çıkışını etkin yapar. Alt taraf "
        "MOSFET'leri bazı koşullarda sürülmeye devam edebilir", "yüksek", "orta"),
    ("charge_pump", "C", "kisa"): (
        "charge pump uçları kısa → pompa çıkışı doğrudan yüklenir, gate sürme "
        "gerilimi oluşmaz; pompa anahtarları aşırı akımla zorlanır — entegrede "
        "kalıcı hasar riski", "kritik", "orta"),
    ("charge_pump_out", "C", "acik"): (
        "pompa çıkış (VCP) depolama kondansatörü eksik → gate sürme gerilimi "
        "dalgalanır/çöker; high-side sürme güvenilmez, UVLO/FAULT olası",
        "yüksek", "orta"),
    ("charge_pump_out", "C", "kisa"): (
        "VCP depolama kondansatörü kısa → pompa çıkışı kısa devre; gate sürme "
        "yok, entegre zorlanır", "kritik", "orta"),
    ("bootstrap", "C", "acik"): (
        "bootstrap kondansatörü eksik → üst MOSFET'in gate'ini faz düğümünün "
        "üzerine çıkaracak gerilim depolanmaz → üst MOSFET açılamaz (ya da "
        "doğrusal bölgede kalıp ısınır)", "yüksek", "orta"),
    ("bootstrap", "C", "kisa"): (
        "bootstrap kondansatörü kısa → BST ile faz (SW) düğümü kısa; üst sürücü "
        "beslemesi yok, sürücü hasar görebilir", "kritik", "orta"),
    ("bootstrap", "D", "acik"): (
        "bootstrap diyotu eksik → bootstrap kondansatörü şarj olmaz → üst "
        "MOSFET sürülemez", "yüksek", "orta"),
    ("bootstrap", "D", "kisa"): (
        "bootstrap diyotu kısa → faz düğümü yükseldiğinde bootstrap düğümü "
        "beslemeye boşalır; sürücü beslemesi aşırı gerilim/akım görür",
        "kritik", "orta"),
    ("soft_start", "C", "acik"): (
        "yumuşak başlatma kondansatörü eksik → çıkış en hızlı (dahili) eğimle "
        "yükselir: yüksek ani akım (inrush), çıkışta aşım olabilir",
        "orta", "orta"),
    ("soft_start", "C", "kisa"): (
        "SS ucu toprağa kısa → yumuşak başlatma gerilimi hiç yükselmez → "
        "regülatör çıkışı başlamaz (sıfırda kalır)", "yüksek", "orta"),
    ("compensation", "*", "acik"): (
        "kompanzasyon ağı eksik → kontrol döngüsü kompanze edilmez: osilasyon "
        "/ kararsızlık ya da çok yavaş tepki (yük basamağında aşım). DC "
        "ölçümde görünmeyebilir", "yüksek", "orta"),
    ("compensation", "*", "kisa"): (
        "COMP ucu kısa → hata yükselteci çıkışı sabitlenir: regülatör "
        "çıkış vermez ya da maksimum görev oranında kalır", "yüksek", "düşük"),
    ("timing", "R", "acik"): (
        "frekans ayar direnci eksik → osilatör frekansı tanımsız: çoğu "
        "entegrede osilatör durur ya da varsayılan frekansa geçer",
        "yüksek", "düşük"),
    ("timing", "R", "kisa"): (
        "frekans ayar ucu kısa → osilatör en yüksek frekansa çıkar ya da "
        "akım sınırına takılır; anahtarlama kayıpları artar", "yüksek", "düşük"),
    ("timing", "C", "acik"): (
        "zamanlama kondansatörü eksik → zamanlayıcı en kısa süreye iner ya da "
        "çalışmaz (gecikme/timeout sıfıra yaklaşır)", "orta", "düşük"),
    ("timing", "C", "kisa"): (
        "zamanlama ucu toprağa kısa → zamanlayıcı hiç dolmaz: gecikme bitmez "
        "(çıkış etkinleşmez) ya da arıza zamanlayıcısı sürekli tetikte",
        "yüksek", "düşük"),
    ("reference", "C", "acik"): (
        "referans decoupling kondansatörü eksik → referans gürültülü, ADC/"
        "karşılaştırıcı doğruluğu düşer; osilasyon olabilir", "orta", "orta"),
    ("reference", "C", "kisa"): (
        "referans ucu toprağa kısa → referans 0 V: buna bağlı ölçüm/regülasyon "
        "tamamen bozulur", "yüksek", "orta"),
    ("internal_ldo", "C", "acik"): (
        "dahili regülatör (bias/LDO) decoupling kondansatörü eksik → dahili "
        "besleme kararsız; entegre UVLO'ya girebilir ya da gate sürme zayıflar",
        "yüksek", "orta"),
    ("internal_ldo", "C", "kisa"): (
        "dahili regülatör çıkışı toprağa kısa → entegre çalışmaz, dahili LDO "
        "akım sınırında zorlanır", "kritik", "orta"),
    ("supply", "C", "acik"): (
        "besleme dekuplaj kondansatörü eksik → anahtarlama anında besleme "
        "çöker/çınlar; resetlenme, gürültü, EMI artışı. DC ölçümde görünmez",
        "orta", "orta"),
    ("supply", "C", "kisa"): (
        "besleme ucu toprağa kısa → rail çöker; kaynağı aşırı akım çeker",
        "kritik", "yüksek"),
    ("crystal", "C", "acik"): (
        "kristal yük kondansatörü eksik → salınım frekansı kayar, başlama "
        "marjı düşer; bazı örneklerde osilatör başlamaz", "orta", "orta"),
    ("crystal", "C", "kisa"): (
        "kristal ucu toprağa kısa → osilatör çalışmaz → entegre saatsiz kalır",
        "yüksek", "yüksek"),
    ("i2c", "R", "acik"): (
        "I2C pull-up direnci eksik → hat yüksek seviyeye çekilemez (açık drain): "
        "aynı hatta başka pull-up yoksa haberleşme durur", "yüksek", "yüksek"),
    ("fault_out", "R", "acik"): (
        "durum/arıza çıkışının pull-up direnci eksik → açık drain çıkış yüksek "
        "seviyeye çıkamaz: okuyan taraf hattı yüzer/sürekli düşük görür "
        "(sahte arıza ya da arıza görülemez)", "orta", "orta"),
    ("enable", "R", "acik"): (
        "EN/SHDN ucunun pull-up/pull-down direnci eksik → giriş yüzer; dahili çekme yoksa "
        "entegre kararsız açılıp kapanabilir", "yüksek", "orta"),
    ("reset", "C", "kisa"): (
        "reset ucu toprağa kısa → entegre sürekli resette kalır", "yüksek", "yüksek"),
    ("reset", "R", "kisa"): (
        "reset hattı doğrudan beslemeye kısa → reset düğmesi/denetleyici hattı "
        "aşağı çekemez (çekerse beslemeyi kısa eder): entegre dışarıdan "
        "resetlenemez", "yüksek", "yüksek"),
    ("enable", "R", "kisa"): (
        "EN/SHDN ucu doğrudan sabit seviyeye bağlanır → entegre yazılımla/"
        "sıralamayla açılıp kapatılamaz", "orta", "orta"),
    ("reset", "R", "acik"): (
        "reset hattının pull-up direnci eksik → reset yüzer; entegre rastgele "
        "resetlenebilir ya da resetten çıkamaz", "yüksek", "orta"),
    ("gate_high", "R", "acik"): (
        "gate direnci eksik → üst MOSFET'in gate'i sürücüden kopar: MOSFET "
        "açılmaz (gate yüzer — kaçak/Miller ile kısmi iletim riski)",
        "yüksek", "yüksek"),
    ("gate_low", "R", "acik"): (
        "gate direnci eksik → alt MOSFET'in gate'i sürücüden kopar: MOSFET "
        "açılmaz (gate yüzer — kaçak/Miller ile kısmi iletim riski)",
        "yüksek", "yüksek"),
    ("gate", "R", "acik"): (
        "gate direnci eksik → MOSFET'in gate'i sürücüden kopar: MOSFET açılmaz",
        "yüksek", "yüksek"),
    ("gate_high", "R", "kisa"): (
        "gate direnci kısa → anahtarlama hızlanır: dV/dt, çınlama ve EMI artar, "
        "sürücü tepe akımı yükselir", "orta", "orta"),
    ("gate_low", "R", "kisa"): (
        "gate direnci kısa → anahtarlama hızlanır: dV/dt, çınlama ve EMI artar, "
        "sürücü tepe akımı yükselir", "orta", "orta"),
}


def _norm(ad: str | None) -> str:
    t = re.sub(r"\([^)]*\)", " ", str(ad or "")).strip().upper()   # açıklama
    t = re.sub(r"^[~/!#]+|[#*]$", "", t)        # aktif-düşük işaretleri
    t = re.sub(r"\s+", "", t)
    return t


def pin_rolu(ad: str | None, metin: str | None = None) -> str | None:
    """Pin adı (ve varsa görev/not metni) → rol kimliği ya da None."""
    ad_rolu = None
    n = _norm(ad)
    if n:
        # alternatif işlev listeleri: "PA9/USART1_TX" → her parça denenir
        for parca in [n] + [p for p in re.split(r"[/,]", n) if p and p != n]:
            for rol, _etiket, kalip in _AD_KALIPLARI:
                if kalip.match(parca):
                    ad_rolu = rol
                    break
            if ad_rolu:
                break
    if ad_rolu and ad_rolu not in _BELIRSIZ:
        return ad_rolu
    metin_rolu = _metin_rolu(metin) if metin else None
    return metin_rolu or ad_rolu


def _metin_rolu(metin: str) -> str | None:
    for rol, kalip in _METIN_KALIPLARI:
        if kalip.search(metin):
            return rol
    baslik = re.split(r"[;.\n]", metin, maxsplit=1)[0]
    for rol, kalip in _BASLIK_KALIPLARI:
        if kalip.search(baslik):
            return rol
    return None


def rol_etkisi(rol: str | None, eleman: str, mod: str):
    """(rol, eleman türü 'C'/'R'/'D', mod 'acik'/'kisa') → (metin, önem, güven)."""
    if not rol:
        return None
    return ROL_ETKI.get((rol, eleman, mod)) or ROL_ETKI.get((rol, "*", mod))
