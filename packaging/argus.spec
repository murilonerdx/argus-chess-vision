# PyInstaller spec — onedir (bibliotecas Qt substituíveis, exigência LGPL).
# Uso: pyinstaller packaging/argus.spec --noconfirm --clean
from pathlib import Path

root = Path(SPECPATH).parent  # noqa: F821 (definido pelo PyInstaller)

a = Analysis(  # noqa: F821
    [str(root / "src" / "argus" / "__main__.py")],
    pathex=[str(root / "src")],
    datas=[
        (str(root / "models"), "models"),
        (str(root / "assets"), "assets"),
    ],
    hiddenimports=["argus.app", "PySide6.QtSvg", "onnxruntime"],
    excludes=["tkinter", "matplotlib", "PySide6.QtWebEngineCore", "PySide6.Qt3DCore"],
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ARGUS",
    console=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="ARGUS")  # noqa: F821
