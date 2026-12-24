import sys

sys.path.insert(0, SPECPATH)
from pyinstaller_common import bundle_options

a = Analysis(['demo_launcher.py'], **bundle_options(SPECPATH))
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='HubAnalyticsDemo', console=True)
