# -*- mode: python ; coding: utf-8 -*-
"""Product 1: PhotoProof Forensic Desktop - PyInstaller spec.
Build: pyinstaller PhotoProof_Desktop.spec --noconfirm
"""

from PyInstaller.utils.hooks import collect_submodules, collect_data_files
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Collect all photoproof submodules
hiddenimports = collect_submodules("photoproof")
hiddenimports += collect_submodules("WebKit")

# Data files to include
datas = [
    ("app.toml", "."),
    ("settings.yaml", "."),
    ("configs", "configs"),
    ("WebKit/static", "WebKit/static"),
    ("WebKit/pages", "WebKit/pages"),
    ("WebKit/components", "WebKit/components"),
]

a = Analysis(
    ["Product1_PhotoProofDesktop/launch_desktop.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=None,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="PhotoProof_Forensic_Desktop",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    codesign_entitlements=None,
    icon=None,
)

app = BUNDLE(
    exe,
    name="PhotoProof_Forensic_Desktop.app",
    bundle_identifier=None,
)
