# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for a one-folder, windowed Windows application.

A one-folder build starts faster than a one-file build: the executable does
not unpack the Python runtime and libraries on every launch.
"""

import sys
from pathlib import Path

ROOT = Path(SPECPATH)
APP_NAME = "Universal Download Link Resolver"

# Python 3.15 ships an abi3t compatibility DLL that cryptography's Rust binding
# imports. PyInstaller does not discover it on its own, so bundle it when present.
binaries = []
_compat_dll = Path(sys.base_prefix) / "abi3t-compat" / "python3t.dll"
if _compat_dll.is_file():
    binaries.append((str(_compat_dll), "."))

a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=[(str(ROOT / "assets" / "app.ico"), "assets")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Pillow is a developer-only dependency for tools/make_icon.py. Excluding
    # PIL keeps the unused image library and its binaries out of the app bundle.
    excludes=["tkinter.test", "test", "pytest", "PIL"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "app.ico"),
    version=str(ROOT / "assets" / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)
