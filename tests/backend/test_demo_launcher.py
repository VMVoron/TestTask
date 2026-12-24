import json
import os
import subprocess
from types import SimpleNamespace

import pytest

import demo_launcher as demo


ACCOUNTS = {'PGUSER': 'reader', 'PGPASSWORD': 'reader-secret-marker',
            'HUB_CACHE_PGUSER': 'cache', 'HUB_CACHE_PGPASSWORD': 'cache-secret-marker'}


def result(code=0, stdout=b'', stderr=b''):
    return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


@pytest.fixture
def docker(monkeypatch):
    monkeypatch.setattr(os, 'get_exec_path', lambda: [str(demo.Path.cwd())])
    monkeypatch.setattr(demo.shutil, 'which', lambda path: path)
    now = [0.0]
    monkeypatch.setattr(demo.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(demo.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))


@pytest.mark.parametrize('probes', [[0], [1, 1, 0]], ids=['ready', 'stopped-then-ready'])
def test_starts_container_and_waits(monkeypatch, docker, probes):
    calls = []
    responses = iter([0, *probes])

    def run(args, timeout):
        calls.append(args[1:])
        assert timeout > 0
        return result(next(responses))

    monkeypatch.setattr(demo, 'run_external', run)
    demo.start_database()
    assert calls == [['start', 'hub-postgres']] + [
        ['exec', 'hub-postgres', 'pg_isready', '-q', '-h', '127.0.0.1', '-p', '5432']] * len(probes)


@pytest.mark.parametrize(('responses', 'message'), [
    ([result(1), result(1)], 'Docker Desktop'),
    ([result(1), result(), result()], 'не найден'),
    ([result(1), result(), result(stdout=b'hub-postgres\r\n')], 'Не удалось запустить'),
])
def test_start_failure(monkeypatch, docker, responses, message):
    calls = iter(responses)
    monkeypatch.setattr(demo, 'run_external', lambda *_: next(calls))
    with pytest.raises(demo.DemoError, match=message):
        demo.start_database()


def test_missing_docker_cli(monkeypatch, docker):
    monkeypatch.setattr(demo.shutil, 'which', lambda _: None)
    with pytest.raises(demo.DemoError, match='Docker CLI'):
        demo.start_database()


def test_postgres_readiness_deadline(monkeypatch, docker):
    timeouts = []

    def run(args, timeout):
        if args[1] == 'exec':
            timeouts.append(timeout)
            raise subprocess.TimeoutExpired(args, timeout)
        return result()

    monkeypatch.setattr(demo, 'run_external', run)
    with pytest.raises(demo.DemoError, match='PostgreSQL'):
        demo.start_database()
    assert max(timeouts) == 5
    assert timeouts[-1] == 1
    assert demo.time.monotonic() == demo.READY_TIMEOUT


@pytest.fixture
def credentials_file(monkeypatch, tmp_path):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    path = tmp_path / 'HubAnalytics' / 'demo' / 'docker-credentials.xml'
    path.parent.mkdir(parents=True)
    return path


def test_missing_credentials(credentials_file):
    with pytest.raises(demo.DemoError, match='не найден'):
        demo.load_credentials()


def test_credentials_from_captured_stdout(monkeypatch, credentials_file):
    credentials_file.touch()

    def run(args, timeout):
        assert args[1:4] == ['-NoProfile', '-NonInteractive', '-EncodedCommand']
        assert timeout == 10
        assert not any(value in ' '.join(args) for value in ACCOUNTS.values() if 'secret' in value)
        return result(stdout=json.dumps(ACCOUNTS).encode())

    monkeypatch.setattr(demo, 'run_external', run)
    assert demo.load_credentials() == ACCOUNTS


@pytest.mark.parametrize('response', [
    result(1, stderr=b'raw secret-marker'), result(stdout=b'raw secret-marker'),
    result(stdout=b'{"PGUSER": "secret-marker"}'),
    result(stdout=json.dumps({**ACCOUNTS, 'HUB_CACHE_PGUSER': 'reader'}).encode()),
])
def test_invalid_credentials_only_show_safe_error(monkeypatch, credentials_file, capsys, response):
    credentials_file.touch()
    dialogs = []
    monkeypatch.setattr(demo, 'run_external', lambda *_: response)
    monkeypatch.setattr(demo.ctypes, 'windll', SimpleNamespace(user32=SimpleNamespace(
        MessageBoxW=lambda *args: dialogs.append(args))), raising=False)
    assert demo.main() == 1
    assert capsys.readouterr().err.strip() == demo.CREDENTIAL_ERROR
    assert dialogs == [(None, demo.CREDENTIAL_ERROR, 'HubAnalytics Demo', 0x10)]


def test_launch_sets_and_restores_environment(monkeypatch):
    monkeypatch.setenv('PGSSLROOTCERT', 'external-ca')
    monkeypatch.setenv('PGPASSWORD', 'existing')
    monkeypatch.delenv('HUB_CACHE_PGPASSWORD', raising=False)
    steps = []
    monkeypatch.setattr(demo, 'load_credentials', lambda: ACCOUNTS)
    monkeypatch.setattr(demo, 'start_database', lambda: steps.append('database'))

    def launch():
        assert steps == ['database']
        assert 'PGSSLROOTCERT' not in os.environ
        expected = {'PGHOST': '127.0.0.1', 'PGPORT': '5432', 'PGDATABASE': 'hub_demo',
                    'PGSSLMODE': 'prefer', 'HUB_CACHE_SCHEMA': 'hub_cache_kiosk01', **ACCOUNTS}
        assert {key: os.environ[key] for key in expected} == expected
        raise KeyboardInterrupt

    monkeypatch.setattr(demo.launcher, 'main', launch)
    assert demo.main() == 0
    assert os.environ['PGPASSWORD'] == 'existing'
    assert os.environ['PGSSLROOTCERT'] == 'external-ca'
    assert 'HUB_CACHE_PGPASSWORD' not in os.environ
