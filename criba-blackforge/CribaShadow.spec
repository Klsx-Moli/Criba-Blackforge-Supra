# -*- mode: python ; coding: utf-8 -*-
"""Paquete conjunto Shadow + SUPRA integrado + BLACKFORGE independiente.

Se entrega como carpeta con sus dependencias y recursos (onedir), que es lo
que el encargo pide: no hace falta instalador ni un unico archivo, y no es un
acceso directo disfrazado de aplicacion.

Los assets de Shadow UI se resuelven por Path(__file__).parent / "assets", asi
que van en la raiz del bundle para que esa ruta siga siendo cierta dentro del
ejecutable.
"""
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules, copy_metadata, get_package_paths

ROOT = Path(os.path.abspath(SPECPATH))
SUPRA_SRC = ROOT.parent / "supra" / "src"

a = Analysis(
    [str(ROOT / "criba_shadow_main.py")],
    pathex=[
        str(ROOT),
        str(ROOT / "src"),
        str(ROOT / "shadow_ui"),
        str(ROOT / "shadow_ui" / "SHADOW_BINDINGS"),
        str(SUPRA_SRC),
    ],
    binaries=[],
    datas=[
        # Shadow UI: los assets se resuelven por Path(__file__).parent / "assets",
        # asi que van en la raiz del bundle.
        (str(ROOT / "shadow_ui" / "assets"), "assets"),
        (str(ROOT / "shadow_ui" / "design.tokens.json"), "."),
        (str(ROOT / "shadow_ui" / "GENERATED" / "ui" / "styles.qss"), "."),
        # criba.constants._resolve_data_root() en modo frozen devuelve
        # _MEIPASS/"data", y de ahi saca theme_criba.json (tokens.py). data/ vive
        # en la raiz del repo, NO dentro del paquete criba, asi que
        # collect_data_files("criba", subdir="data") no encontraba nada y el
        # .exe reventaba con FileNotFoundError: theme_criba.json.
        (str(ROOT / "data"), "data"),
        (str(ROOT / "schemas"), "schemas"),
        # SUPRA serves the actual frontend relative to supra_agentic.__file__.
        # Collecting Python submodules does not include these static assets.
        (str(SUPRA_SRC / "supra_agentic" / "web"), "supra_agentic/web"),
    ] + copy_metadata("criba"),
    hiddenimports=[
        "criba.dossier_workflow",
        "criba.dossier_workflow_cli",
        "criba.ui.dossier_workflow_view",
        # Shadow UI: modulos sueltos, no visibles para el analisis estatico
        "shadow_window",
        "shadow_context",
        "shadow_bundle_probe",  # opt-in isolated EXE end-to-end CI probe
        "shadow_invention_probe",  # real provider, save and fresh-process recovery
        "SHADOW_BINDINGS",
        "SHADOW_BINDINGS.bindings",
        # SUPRA completo: el exe arranca el servidor real
        "supra_agentic",
        "supra_agentic.service",
        "supra_agentic.state",
        "uvicorn",
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        "uvicorn.server",
        # UI de CRIBA
        "criba",
        "criba.storage",
        "criba.constants",
        "criba.ui",
        "criba.ui.actions",
        "criba.ui.i18n",
        "criba.ui.interpreter",
        "criba.ui.ranking",
        "criba.ui.theme",
        "criba.ui.tokens",
        "criba.ui.widgets",
        "criba.ui.panels",
        "criba.ui.dialogs",
        "criba.ui.blackforge_screen",
        "criba.integrations",
        "criba.integrations.supra_client",
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "PySide6.QtNetwork",
    ]
    + collect_submodules("supra_agentic")
    + collect_submodules("criba.integrations"),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Shadow no depende de la interfaz BLACKFORGE; se construye aparte.
        "blackforge",
        "pytest",
        "_pytest",
        "matplotlib",
        "tkinter",
    ],
    noarchive=False,
    optimize=0,
)

# Independent executable, same onedir root. It does not import the Shadow
# launcher or start SUPRA a second time. No hardware authorization is enabled.
bf = Analysis(
    [str(ROOT / "scripts" / "blackforge_entry_gui.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[(str(ROOT / "data"), "data"),
           (str(ROOT / "imports" / "blackforge_v2"), "imports/blackforge_v2"),
           (str(ROOT / "schemas"), "schemas")] + copy_metadata("criba"),
    hiddenimports=["criba.blackforge_gui", "criba.ui.blackforge_window",
                   "criba.ui.model_settings_dialog", "criba.blackforge_catalog",
                   "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=["pytest", "_pytest", "matplotlib", "tkinter"],
    noarchive=False, optimize=0,
)

# Qt's Windows wheel uses the Windows ICU API. A tool on PATH (for example
# Poppler) may supply another icuuc.dll with versioned exports; freezing that
# DLL prevents QtCore from loading. Preserve Qt-owned ICU, reject foreign ICU
# and its companion data DLLs so the OS dependency resolves normally.
if os.name == "nt":
    qt_package = Path(get_package_paths("PySide6")[1]).resolve()
    foreign_icu_dirs = {
        Path(source).resolve().parent
        for destination, source, _kind in a.binaries + bf.binaries
        if Path(destination).name.lower() == "icuuc.dll"
        and not Path(source).resolve().is_relative_to(qt_package)
    }
    for analysis in (a, bf):
        analysis.binaries = [
            entry for entry in analysis.binaries
            if not (
                Path(entry[1]).resolve().parent in foreign_icu_dirs
                and Path(entry[0]).name.lower().startswith("icu")
                and Path(entry[0]).suffix.lower() == ".dll"
            )
        ]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CribaShadow",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # upx mete falseos de antivirus en un exe de escritorio
    console=False,  # es una app de ventana; los errores se muestran en un dialogo
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

bf_exe = EXE(
    PYZ(bf.pure), bf.scripts, [], exclude_binaries=True,
    name="BLACKFORGE", debug=False, strip=False, upx=False, console=False,
    bootloader_ignore_signals=False, disable_windowed_traceback=False,
)

# Reject incompatible destination collisions before COLLECT can choose one.
# Identical content at the same path is shared between the two executables.
import hashlib


def joint_toc(*groups):
    files = {}
    for group in groups:
        for destination, source, kind in group:
            key = os.path.normcase(destination)
            previous = files.get(key)
            if previous is not None:
                _, old_source, old_kind = previous
                if old_kind != kind:
                    raise ValueError(f"Joint build TOC type conflict: {destination}")
                if source != old_source:
                    if (kind == "SYMLINK" or
                            hashlib.sha256(Path(source).read_bytes()).digest() !=
                            hashlib.sha256(Path(old_source).read_bytes()).digest()):
                        raise ValueError(f"Joint build TOC collision: {destination}")
                continue
            files[key] = (destination, source, kind)
    return list(files.values())


coll = COLLECT(
    exe,
    bf_exe,
    joint_toc(a.binaries, bf.binaries, a.datas, bf.datas),
    strip=False,
    upx=False,
    upx_exclude=[],
    name="CribaShadow",
)
