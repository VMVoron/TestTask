import base64
import ctypes
import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import launcher


CONTAINER = 'hub-postgres'
PORT = '5432'
READY_TIMEOUT = 30
CREDENTIALS_FILE = r'%LOCALAPPDATA%\HubAnalytics\demo\docker-credentials.xml'
CREDENTIAL_ERROR = f'Не удалось прочитать {CREDENTIALS_FILE}. Настройте реквизиты для текущего пользователя Windows.'
DOCKER_UNAVAILABLE = 'Docker недоступен. Запустите Docker Desktop и дождитесь запуска движка.'
DB_TIMEOUT = f'PostgreSQL в контейнере {CONTAINER} не ответил за {READY_TIMEOUT} секунд.'

READ_CREDENTIALS = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$file = Join-Path $env:LOCALAPPDATA 'HubAnalytics\demo\docker-credentials.xml'
$account = Import-Clixml -LiteralPath $file
if ($account.Reader -isnot [pscredential] -or $account.Cache -isnot [pscredential]) { exit 1 }
@{
    PGUSER = $account.Reader.UserName
    PGPASSWORD = $account.Reader.GetNetworkCredential().Password
    HUB_CACHE_PGUSER = $account.Cache.UserName
    HUB_CACHE_PGPASSWORD = $account.Cache.GetNetworkCredential().Password
} | ConvertTo-Json -Compress
'''
CREDENTIAL_KEYS = {'PGUSER', 'PGPASSWORD', 'HUB_CACHE_PGUSER', 'HUB_CACHE_PGPASSWORD'}


class DemoError(Exception):
    pass


def run_external(args, timeout):
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
                   env={key: value for key, value in os.environ.items() if key not in CREDENTIAL_KEYS})
    # Frozen DLLs are for our process, not for Docker or Windows PowerShell.
    bundle_dir = getattr(sys, '_MEIPASS', None)
    if bundle_dir:
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        process = subprocess.Popen(args, **options)
    finally:
        if bundle_dir:
            ctypes.windll.kernel32.SetDllDirectoryW(bundle_dir)
    with process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            process.kill()
            process.communicate()
            raise
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def load_credentials():
    local = os.environ.get('LOCALAPPDATA')
    if not local:
        raise DemoError(f'Папка %LOCALAPPDATA% недоступна. Ожидается файл {CREDENTIALS_FILE}.')
    path = Path(local) / 'HubAnalytics' / 'demo' / 'docker-credentials.xml'
    powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        path.stat()
    except FileNotFoundError:
        raise DemoError(f'Файл реквизитов не найден: {CREDENTIALS_FILE}.') from None
    except OSError:
        raise DemoError(CREDENTIAL_ERROR) from None

    try:
        # EncodedCommand preserves the static script's quoting; secrets are only in the captured pipe.
        script = base64.b64encode(READ_CREDENTIALS.encode('utf-16-le')).decode('ascii')
        result = run_external([str(powershell), '-NoProfile', '-NonInteractive', '-EncodedCommand', script], 10)
        if result.returncode == 0:
            accounts = json.loads(result.stdout.decode('utf-8-sig'))
            if (isinstance(accounts, dict) and accounts.keys() == CREDENTIAL_KEYS
                    and all(isinstance(value, str) and value.strip() and '\0' not in value
                            for value in accounts.values())
                    and accounts['PGUSER'] != accounts['HUB_CACHE_PGUSER']):
                return accounts
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    raise DemoError(CREDENTIAL_ERROR)


def start_database():
    # Use an explicit executable path; do not resolve from the project or EXE directory.
    docker = next((found for part in os.get_exec_path() if Path(part).is_absolute()
                   if (found := shutil.which(str(Path(part) / 'docker.exe')))), None)
    if docker is None:
        raise DemoError('Не найден Docker CLI (docker.exe). Проверьте установку Docker Desktop и PATH.')
    try:
        started = run_external([docker, 'start', CONTAINER], 30)
        if started.returncode:
            engine = run_external([docker, 'info', '--format', '{{.ServerVersion}}'], 10)
            if engine.returncode:
                raise DemoError(DOCKER_UNAVAILABLE)
            containers = run_external([docker, 'container', 'ls', '--all', '--filter',
                                       f'name=^/{CONTAINER}$', '--format', '{{.Names}}'], 10)
            if containers.returncode == 0 and CONTAINER.encode() not in containers.stdout.splitlines():
                raise DemoError(f'Контейнер {CONTAINER} не найден. Проверьте настройку демостенда и контекст Docker.')
            raise DemoError(f'Не удалось запустить контейнер {CONTAINER}. Проверьте его состояние в Docker Desktop.')
    except (OSError, subprocess.TimeoutExpired):
        raise DemoError(DOCKER_UNAVAILABLE) from None

    probe = [docker, 'exec', CONTAINER, 'pg_isready', '-q', '-h', '127.0.0.1', '-p', PORT]
    deadline = time.monotonic() + READY_TIMEOUT
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            if run_external(probe, min(5, remaining)).returncode == 0:
                return
        except subprocess.TimeoutExpired:
            pass
        except OSError:
            raise DemoError(DOCKER_UNAVAILABLE) from None
        time.sleep(max(0, min(1, deadline - time.monotonic())))
    raise DemoError(DB_TIMEOUT)


def launch_demo():
    settings = {'PGHOST': '127.0.0.1', 'PGPORT': PORT, 'PGDATABASE': 'hub_demo',
                'PGSSLMODE': 'prefer', 'PGSSLROOTCERT': None, 'HUB_CACHE_SCHEMA': 'hub_cache_kiosk01',
                **load_credentials()}
    start_database()
    previous = {key: os.environ.get(key) for key in settings}
    try:
        for key, value in settings.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        launcher.main()
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def main():
    try:
        launch_demo()
    except DemoError as exc:
        message = str(exc)
        print(message, file=sys.stderr, flush=True)
        ctypes.windll.user32.MessageBoxW(None, message, 'HubAnalytics Demo', 0x10)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == '__main__':
    multiprocessing.freeze_support()
    sys.exit(main())
