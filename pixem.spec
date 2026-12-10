# -*- mode: python ; coding: utf-8 -*-
import ast
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules


def _read_default_version() -> str:
    """Reads DEFAULT_VERSION from src/about_dialog.py without importing Qt."""
    try:
        with open("src/about_dialog.py", encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "DEFAULT_VERSION":
                        if isinstance(node.value, ast.Constant) and isinstance(
                            node.value.value, str
                        ):
                            return node.value.value
    except OSError:
        pass
    return "0.5.0"


_app_version = _read_default_version()

pystitch_hiddenimports = collect_submodules("pystitch")
pystitch_datas = collect_data_files("pystitch")
coloraide_hiddenimports = collect_submodules("coloraide")
coloraide_datas = collect_data_files("coloraide")
uvicorn_hiddenimports = collect_submodules("uvicorn")

_exe_icon = None
if sys.platform == "darwin" and os.path.exists("src/res/Pixem.icns"):
    _exe_icon = ["src/res/Pixem.icns"]
elif sys.platform == "win32" and os.path.exists("src/res/logo.ico"):
    _exe_icon = ["src/res/logo.ico"]

a = Analysis(
    ['src/main.py'],
    pathex=['src'],
    binaries=[],
    datas=pystitch_datas + coloraide_datas + [("src/embroidery/palettes/*.json", "embroidery/palettes")],
    hiddenimports=pystitch_hiddenimports + coloraide_hiddenimports + uvicorn_hiddenimports,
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

_codesign_identity = (
    os.environ.get("PIXEM_CODESIGN_IDENTITY") or None
    if sys.platform == "darwin"
    else None
)
_entitlements_file = (
    os.environ.get("PIXEM_ENTITLEMENTS_FILE") or None
    if sys.platform == "darwin"
    else None
)
_use_upx = sys.platform.startswith("linux")

if sys.platform.startswith("linux") or sys.platform == "darwin":
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name='pixem',
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=_use_upx,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=_codesign_identity,
        entitlements_file=_entitlements_file,
        icon=_exe_icon,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=_use_upx,
        upx_exclude=[],
        name='pixem',
    )
    if sys.platform == "darwin":
        app = BUNDLE(
            coll,
            name='pixem.app',
            icon='src/res/Pixem.icns',
            bundle_identifier='moe.retro.pixem',
            version=_app_version,
            info_plist={
                'CFBundleShortVersionString': _app_version,
                'NSHighResolutionCapable': True,
            },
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
