import sys

sys.path.insert(0, SPECPATH)
from pyinstaller_common import bundle_options

a = Analysis(['launcher.py'], **bundle_options(SPECPATH))
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='HubAnalytics', console=True)
coll = COLLECT(exe, a.binaries, a.datas, name='HubAnalytics')
