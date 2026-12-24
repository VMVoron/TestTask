from contextlib import nullcontext

import psycopg2
import pytest

from analytics_app.cache_db import COMMIT_UNKNOWN, CacheDatabase
from analytics_app.source import Source
from analytics_app.store import Store


def test_cache_configuration_is_lazy_and_does_not_fall_back_to_source_role(monkeypatch):
    monkeypatch.setenv('PGUSER', 'hub_reader')
    monkeypatch.setenv('HUB_CACHE_SCHEMA', 'hub_cache_a')
    monkeypatch.delenv('HUB_CACHE_PGUSER', raising=False)
    monkeypatch.setenv('HUB_CACHE_PGPASSWORD', 'secret-marker')
    store = Store(Source())
    with pytest.raises(ValueError, match='отдельные реквизиты') as exc:
        store.catalog()
    assert 'secret-marker' not in str(exc.value)


@pytest.mark.parametrize('readonly', [False, True])
def test_lost_commit_confirmation_never_retries(monkeypatch, readonly):
    class Connection:
        commits = 0
        closed = False

        def set_session(self, **opts):
            assert opts['readonly'] == readonly

        def cursor(self):
            return nullcontext()

        def commit(self):
            self.commits += 1
            raise psycopg2.OperationalError('private driver data')

        def close(self):
            self.closed = True

    cache = CacheDatabase(Source())
    monkeypatch.setattr(cache, '_metadata', lambda _: 10)
    conn = Connection()
    with pytest.raises(psycopg2.OperationalError if readonly else ValueError) as exc:
        with cache.transaction(conn, readonly=readonly, key=10):
            pass
    assert conn.commits == 1 and conn.closed is not readonly
    if not readonly:
        assert str(exc.value) == COMMIT_UNKNOWN
