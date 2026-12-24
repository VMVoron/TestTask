from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata


def bundle_options(spec_dir):
    root = Path(spec_dir)
    data = [(str(root / 'main.py'), '.'), (str(root / '.streamlit/config.toml'), '.streamlit'),
            (str(root / 'sql/reports'), 'sql/reports')] + collect_data_files('streamlit')
    for name in ['streamlit', 'sqlglot', 'pandas', 'loguru']:
        data += copy_metadata(name)
    hidden = collect_submodules('analytics_app') + ['sqlglot.dialects.postgres',
                                                   'streamlit.runtime.scriptrunner.magic_funcs']
    return dict(pathex=[str(root)], datas=data, hiddenimports=hidden, excludes=['duckdb', '_duckdb'])
