# PhotoProof PyInstaller spec file
# Build: pyinstaller photoproof_app.spec --noconfirm

from PyInstaller.utils.hooks import collect_submodules, collect_data_files
import sys
import os

# Add the project root to path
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
    ["main.py"],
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
    name="PhotoProof",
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
    icon=None,  # Add icon path here: "media/icon.ico"
)

app = BUNDLE(
    exe,
    name="PhotoProof.app",
    bundle_identifier=None,
)
