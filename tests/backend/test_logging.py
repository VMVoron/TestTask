from concurrent.futures import ThreadPoolExecutor
import os
import time

import pytest
from loguru import logger

from analytics_app import logging_setup as logs


@pytest.fixture(autouse=True)
def isolated_logging(monkeypatch):
    monkeypatch.setattr(logs, '_attempted', False)
    monkeypatch.setattr(logs, '_failed', False)
    yield
    logs.shutdown_logging()


def test_ext_logging_initializes_once_across_sessions(tmp_path):
    """Конкурентные старты создают один sink, а недоступный путь не мешает работе."""
    with ThreadPoolExecutor(max_workers=4) as threads:
        assert all(threads.map(logs.setup_logging, [tmp_path]*8))
    logger.complete()
    assert len(list(tmp_path.glob('hub-*.log'))) == 1
    logs.shutdown_logging()
    logs._attempted = False
    conflicting = tmp_path / 'not-directory'
    conflicting.touch()
    assert not logs.setup_logging(conflicting) and logs.log_warning()


def test_ext_logging_rotates_and_removes_expired_files(tmp_path, monkeypatch):
    """При старте удаляется просроченный файл, а размер и смена суток ротируют журнал."""
    start = time.time()
    expired = tmp_path / 'hub-20010101-1-000000000001.log'
    recent = tmp_path / 'hub-20010101-1-000000000002.log'
    unrelated = tmp_path / 'notes.log'
    for file in (expired, recent, unrelated):
        file.touch()
    os.utime(expired, (start, start-logs.MAX_AGE-60))
    os.utime(unrelated, (start, start-logs.MAX_AGE-60))
    assert logs.setup_logging(tmp_path)
    logger.complete()
    assert not expired.exists() and recent.exists() and unrelated.exists()
    first = logs._sink.current
    monkeypatch.setattr(logs, 'MAX_BYTES', 90)
    logs.event('publish', tables=6)
    logger.complete()
    assert logs._sink.current != first
    second = logs._sink.current
    monkeypatch.setattr(logs, 'MAX_BYTES', 1024)
    monkeypatch.setattr(logs.time, 'time', lambda: start+86400)
    logs.event('publish', tables=6)
    logger.complete()
    assert logs._sink.current != second


def test_ext_logging_excludes_sensitive_data(tmp_path):
    """Не попадают сырые исключения, неизвестные поля и сторонние сообщения."""
    assert logs.setup_logging(tmp_path)
    secret = 'SYNTHETIC_SECRET_MARKER'
    with pytest.raises(ValueError):
        with logs.operation('run') as operation_id:
            logs.event('validation', 'WARNING', password=secret, rows=2)
            logger.warning(secret)
            raise ValueError(secret)
    logger.complete()
    data = logs._sink.current.read_text(encoding='utf-8')
    assert secret not in data and operation_id in data and 'rows=2' in data
