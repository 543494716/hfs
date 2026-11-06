# -*- mode: python ; coding: utf-8 -*-

a = Analysis(
    ['gui_server.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('templates', 'templates'),
        ('hfs_config.json', '.'),
        ('app.py', '.'),
        ('hfs_icon.ico', '.')
    ],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=None,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='HFSManager',
    version='version_info.txt',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    runtime_tmpdir=None,
    console=False,
    onefile=True,
    icon='hfs_icon.ico',
)