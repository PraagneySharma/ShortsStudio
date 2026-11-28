# -*- mode: python ; coding: utf-8 -*-
"""Shorts Studio Windows onedir build.

Usage: py -3.13 -m PyInstaller --noconfirm --clean ShortsStudio.spec
Only application code, required libraries, icon, and fonts are bundled.
User downloads, OAuth credentials, and generated videos are NOT bundled.
"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

project = Path(SPECPATH)
icon = project / "assets" / "shorts_studio.ico"
version = project / "assets" / "shorts_studio_version.txt"

datas = [
    (str(icon), "assets"),
    (str(project / "assets" / "fonts"), "assets/fonts"),
]
datas += collect_data_files("customtkinter")
datas += collect_data_files("yt_dlp_ejs")
datas += copy_metadata("yt-dlp")
datas += copy_metadata("yt-dlp-ejs")

a = Analysis(
    [str(project / "shorts_builder" / "__main__.py")],
    pathex=[str(project)],
    binaries=[],
    datas=datas,
    hiddenimports=["shorts_builder.rendering.compiler", "shorts_builder.rendering.fast_render", "faster_whisper", "ctranslate2"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Optional ML ecosystems are not used by the bundled OCR renderer.
    # EasyOCR runs on PyTorch; it does not require TensorFlow/Keras/JAX.
    excludes=[
        "tensorflow", "keras", "tensorboard", "jax", "jaxlib",
        "matplotlib", "IPython", "notebook", "pandas",
        "transformers",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Shorts Studio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(icon),
    version=str(version),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ShortsStudio",
)
