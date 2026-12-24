import multiprocessing
import socket
import sys
import threading
import time
import tomllib
import urllib.request
import webbrowser
from pathlib import Path


def theme_flags(app_dir):
    # Streamlit resolves its config from CWD, which may not be the app directory.
    with (app_dir / '.streamlit' / 'config.toml').open('rb') as config:
        theme = tomllib.load(config)['theme']
    return [f'--theme.{key}={str(value).lower() if isinstance(value, bool) else value}'
            for key, value in theme.items()]


def browser(url):
    for _ in range(100):
        try:
            with urllib.request.urlopen(url + '/_stcore/health', timeout=1) as response:
                if response.read() == b'ok':
                    webbrowser.open(url)
                    return
        except OSError:
            pass
        time.sleep(0.2)


def main():
    from analytics_app.logging_setup import setup_logging, shutdown_logging
    from streamlit.web import cli

    setup_logging()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    print(f'{url} · Ctrl+C для остановки', flush=True)
    if '--no-browser' not in sys.argv:
        threading.Thread(target=browser, args=(url,), daemon=True).start()
    app_dir = Path(__file__).resolve().parent
    sys.argv = ['streamlit', 'run', str(app_dir / 'main.py'),
                '--server.address=127.0.0.1', f'--server.port={port}', '--server.headless=true',
                '--server.fileWatcherType=none', '--browser.gatherUsageStats=false', '--global.developmentMode=false',
                *theme_flags(app_dir)]
    try:
        cli.main()
    except SystemExit as exc:
        if exc.code:
            print('Не удалось запустить локальный сервер. Если порт занят, перезапустите приложение.')
        raise
    finally:
        shutdown_logging()


if __name__ == '__main__':
    multiprocessing.freeze_support()
    main()
