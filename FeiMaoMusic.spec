# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks import collect_dynamic_libs
from PyInstaller.utils.hooks import collect_all

datas = [('assets', 'assets'), ('ffmpeg.exe', '.')]
binaries = []
hiddenimports = ['PyQt5.QtMultimedia', 'PyQt5.QtMultimediaWidgets']
datas += collect_data_files('certifi')
tmp_ret = collect_all('musicdl')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['feimao_gui.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
import os
_vc_names = {'vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140.dll',
             'msvcp140_1.dll', 'msvcp140_2.dll', 'ucrtbase.dll'}
_sys32 = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'System32')
_clean, _seen = [], set()
for _item in a.binaries:
    _dst, _src = _item[0], _item[1]
    _name = os.path.basename(_dst).lower()
    if _name in _vc_names:
        if _name not in _seen:
            _sys_file = os.path.join(_sys32, _name)
            _clean.append((_name, _sys_file if os.path.isfile(_sys_file) else _src, 'BINARY'))
            _seen.add(_name)
        continue
    _clean.append((_dst, _src, 'BINARY'))
a.binaries = _clean

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='FeiMaoMusic',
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
    icon=['assets/feimao-studio.ico'],
)
