from datetime import date

import psycopg2
import pytest
from psycopg2 import extensions

from analytics_app import source


def test_tz04_pool_is_lazy_and_configuration_errors_are_safe(monkeypatch):
    """Конструктор не подключается, а ошибки конфигурации не раскрывают секреты."""
    monkeypatch.setenv('PGUSER', 'hub_reader')
    monkeypatch.delenv('PGDATABASE', raising=False)
    monkeypatch.setenv('PGPASSWORD', 'secret-test-marker')
    opened = []

    def deny(*args, **kwargs):
        opened.append(True)
        raise psycopg2.OperationalError('secret-test-marker')

    monkeypatch.setattr(source, 'ThreadedConnectionPool', deny)
    local = source.Source()
    with pytest.raises(ValueError, match='параметры PostgreSQL'):
        local.catalog()
    assert not opened
    monkeypatch.setenv('PGDATABASE', 'hub_demo')
    monkeypatch.setenv('PGHOST', '127.0.0.1')
    with pytest.raises(ValueError, match='Не удалось') as exc:
        source.Source().catalog()
    assert opened and 'secret-test-marker' not in str(exc.value)


def test_tz04_pool_rolls_back_releases_and_discards_bad_connections(monkeypatch):
    """После ошибки откат освобождает слот; неизвестное состояние выбраковывается."""
    class Connection:
        closed = False
        transaction_status = extensions.TRANSACTION_STATUS_IDLE

        @property
        def info(self):
            return self

        def set_session(self, *, readonly, isolation_level):
            assert readonly and isolation_level == 'REPEATABLE READ'

        def cursor(self):
            return self

        def __enter__(self):
            self.transaction_status = extensions.TRANSACTION_STATUS_INTRANS
            return self

        def __exit__(self, *_):
            return False

        def commit(self):
            self.transaction_status = extensions.TRANSACTION_STATUS_IDLE

        def rollback(self):
            self.transaction_status = extensions.TRANSACTION_STATUS_IDLE

    conn, returned = Connection(), []

    class Pool:
        def getconn(self):
            assert conn.transaction_status == extensions.TRANSACTION_STATUS_IDLE
            return conn

        def putconn(self, connection, close):
            assert connection is conn
            returned.append((connection.transaction_status, close))

    service = source.Source()
    monkeypatch.setattr(service, '_get_pool', Pool)
    with pytest.raises(ValueError, match='Не удалось'):
        with service._cursor():
            raise psycopg2.ProgrammingError
    with service._cursor():
        pass
    with pytest.raises(ValueError, match='Не удалось'):
        with service._cursor():
            conn.transaction_status = extensions.TRANSACTION_STATUS_UNKNOWN
            raise psycopg2.OperationalError
    assert returned == [(extensions.TRANSACTION_STATUS_IDLE, False)]*2 + [
        (extensions.TRANSACTION_STATUS_UNKNOWN, True)]


def test_tz04_source_interval_compression_preserves_gaps():
    """Сжатие сохраняет пробел по датам и не склеивает разные хабы."""
    first, second, fourth = (date(2024, 1, n) for n in (1, 2, 4))
    assert source.pair_intervals({(1, first), (1, second), (1, fourth), (2, second)}) == [
        (1, first, second), (1, fourth, fourth), (2, second, second)]
