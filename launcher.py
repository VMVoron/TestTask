import multiprocessing
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path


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


if __name__ == '__main__':
    multiprocessing.freeze_support()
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
    sys.argv = ['streamlit', 'run', str(Path(__file__).with_name('main.py')),
                '--server.address=127.0.0.1', f'--server.port={port}', '--server.headless=true',
                '--server.fileWatcherType=none', '--browser.gatherUsageStats=false', '--global.developmentMode=false']
    try:
        cli.main()
    except SystemExit as exc:
        if exc.code:
            print('Не удалось запустить локальный сервер. Если порт занят, перезапустите приложение.')
        raise
    finally:
        shutdown_logging()
