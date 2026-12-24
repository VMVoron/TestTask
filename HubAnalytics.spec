from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

data = [('main.py', '.'), ('sql/reports', 'sql/reports')] + collect_data_files('streamlit')
for name in ['streamlit', 'sqlglot', 'pandas', 'loguru']:
    data += copy_metadata(name)
hidden = collect_submodules('analytics_app') + ['sqlglot.dialects.postgres']
hidden += ['streamlit.runtime.scriptrunner.magic_funcs']
a = Analysis(['launcher.py'], datas=data, hiddenimports=hidden, excludes=['duckdb', '_duckdb'])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='HubAnalytics', console=True)
coll = COLLECT(exe, a.binaries, a.datas, name='HubAnalytics')
