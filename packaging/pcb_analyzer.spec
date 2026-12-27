# PyInstaller tanımı: tek dosya, konsolsuz Windows uygulaması.
#   pyinstaller packaging/pcb_analyzer.spec --noconfirm
# Çıktı: dist/KARTAI-Sematik-Analizi.exe
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = SPECPATH + "/.."

# Uygulamanın kullanmadığı büyük Qt modülleri pakete girmesin.
QT_EXCLUDES = [f"PySide6.{m}" for m in (
    "Qt3DAnimation", "Qt3DCore", "Qt3DExtras", "Qt3DInput", "Qt3DLogic", "Qt3DRender", "QtBluetooth",
    "QtCharts", "QtDataVisualization", "QtGraphs", "QtLocation", "QtMultimedia", "QtMultimediaWidgets",
    "QtNetworkAuth", "QtNfc", "QtPdf", "QtPdfWidgets", "QtPositioning", "QtQml", "QtQuick", "QtQuick3D",
    "QtQuickControls2", "QtQuickWidgets", "QtRemoteObjects", "QtScxml", "QtSensors", "QtSerialBus",
    "QtSerialPort", "QtSpatialAudio", "QtSql", "QtSvgWidgets", "QtTest", "QtTextToSpeech", "QtWebChannel",
    "QtWebEngineCore", "QtWebEngineQuick", "QtWebEngineWidgets", "QtWebSockets", "QtWebView", "QtDesigner",
    "QtHelp", "QtOpenGL", "QtOpenGLWidgets", "QtUiTools", "QtXml", "QtHttpServer", "QtConcurrent",
)]

a = Analysis(
    [SPECPATH + "/launcher.py"],
    pathex=[ROOT + "/src"],
    # pypdfium2: PDF raporu (pdfium.dll ve sürüm dosyaları pakete girmeli).
    binaries=collect_dynamic_libs("pypdfium2_raw"),
    datas=collect_data_files("pcb_analyzer") + collect_data_files("pypdfium2_raw") + collect_data_files("pypdfium2"),
    hiddenimports=collect_submodules("pcb_analyzer") + collect_submodules("keyring.backends") + ["truststore"]
    + collect_submodules("pypdfium2") + collect_submodules("pypdfium2_raw") + collect_submodules("openpyxl"),
    excludes=QT_EXCLUDES + ["tkinter", "pytest", "matplotlib", "numpy", "scipy", "pandas", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="KARTAI-Sematik-Analizi",
    console=False,
    upx=False,
)
