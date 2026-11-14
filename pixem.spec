# -*- mode: python ; coding: utf-8 -*-
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

pystitch_hiddenimports = collect_submodules("pystitch")
pystitch_datas = collect_data_files("pystitch")
coloraide_hiddenimports = collect_submodules("coloraide")
coloraide_datas = collect_data_files("coloraide")

_exe_icon = None
if sys.platform == "darwin" and os.path.exists("src/res/Pixem.icns"):
    _exe_icon = ["src/res/Pixem.icns"]
elif sys.platform == "win32" and os.path.exists("src/res/logo.ico"):
    _exe_icon = ["src/res/logo.ico"]

a = Analysis(
    ['src/main.py'],
    pathex=['src'],
    binaries=[],
    datas=pystitch_datas + coloraide_datas,
    hiddenimports=pystitch_hiddenimports + coloraide_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "tkinter",
        "scipy",
        "pandas",
        "IPython",
        "jupyter",
        "notebook",
        "pytest",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

if sys.platform.startswith("linux"):
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name='pixem',
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=_exe_icon,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=True,
        upx_exclude=[],
        name='pixem',
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name='pixem',
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=_exe_icon,
    )
    if sys.platform == "darwin":
        app = BUNDLE(
            exe,
            name='pixem.app',
            icon='src/res/Pixem.icns',
            bundle_identifier=None,
        )
