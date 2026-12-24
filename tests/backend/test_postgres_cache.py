from contextlib import closing, contextmanager
from datetime import date
from decimal import Decimal
from io import BytesIO
import multiprocessing
import os
from time import monotonic
from zipfile import ZipFile

import psycopg2
from psycopg2 import sql
import pytest

from analytics_app.cache_db import SCHEMA_VERSION
from analytics_app.export import csv_bytes, zip_bytes
from analytics_app.queries import PACKAGES
from analytics_app.source import Source
from analytics_app.store import Store

pytestmark = pytest.mark.postgres
DAILY = PACKAGES['Дневные показатели']
SHIP = [DAILY[0]]


def day(n):
    return date(2024, 1, n)


@pytest.fixture
def cache_a():
    store = Store(Source())
    store.clear()
    yield store
    store.clear()


@pytest.fixture
def cache_b(monkeypatch, cache_a):
    with monkeypatch.context() as patch:
        for name in ('HUB_CACHE_SCHEMA', 'HUB_CACHE_PGUSER', 'HUB_CACHE_PGPASSWORD'):
            patch.setenv(name, os.environ[f'{name}_B'])
        store = Store(Source())
    assert store._cache.schema != cache_a._cache.schema
    assert store._cache.role != cache_a._cache.role
    store.clear()
    yield store
    store.clear()


@pytest.fixture
def admin():
    with closing(psycopg2.connect(**Source().endpoint(), user=os.environ['HUB_TEST_ADMIN_PGUSER'],
                                  password=os.getenv('HUB_TEST_ADMIN_PGPASSWORD', ''))) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            assert 160000 <= conn.server_version < 170000
            yield cur


def connect(runtime):
    if isinstance(runtime, Store):
        return psycopg2.connect(**runtime.source.endpoint(), user=runtime._cache.role,
                               password=runtime._cache._password)
    return psycopg2.connect(**runtime.endpoint(), user=runtime.role, password=runtime._password)


def test_effective_acl_and_clear_are_installation_local(cache_a, cache_b):
    assert len(cache_a.catalog(sync=True)[0]) == len(cache_b.catalog(sync=True)[0]) == 40
    a = cache_a.run(SHIP, [1], day(1), day(3))
    b = cache_b.run(SHIP, [1], day(1), day(3))
    for own, other in ((cache_a, cache_b), (cache_b, cache_a)):
        with closing(connect(own)) as conn, conn.cursor() as cur:
            conn.autocommit = True
            schema = sql.Identifier(own._cache.schema)
            foreign = sql.Identifier(other._cache.schema)
            for stmt in (
                sql.SQL('SELECT * FROM {}.history').format(foreign),
                sql.SQL('DELETE FROM {}.history').format(foreign),
                sql.SQL('SELECT * FROM {}.imported_templates').format(foreign),
                sql.SQL('UPDATE {}.imported_templates SET archived=true').format(foreign),
                sql.SQL('DELETE FROM {}.imported_templates').format(schema),
                sql.SQL("UPDATE {}.imported_templates SET definition=''").format(schema),
                sql.SQL('TRUNCATE {}.history').format(schema),
                sql.SQL('UPDATE {}.metadata SET version = 2').format(schema),
                sql.SQL('CREATE TABLE {}.denied (id integer)').format(schema),
                sql.SQL('CREATE TEMP TABLE denied (id integer)'),
                sql.SQL('SELECT * FROM public.metrics_daily LIMIT 1'),
                sql.SQL('DELETE FROM public.metrics_daily WHERE false'),
            ):
                with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                    cur.execute(stmt)
    with closing(connect(cache_a.source)) as conn, conn.cursor() as cur:
        conn.autocommit = True
        cur.execute('SELECT count(*) FROM public.metrics_daily')
        assert cur.fetchone() == (87597,)
        for store in (cache_a, cache_b):
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(sql.SQL('SELECT * FROM {}.history').format(sql.Identifier(store._cache.schema)))
    assert csv_bytes(cache_a, a, 0)
    cache_a.clear()
    assert cache_a.catalog() == ([], None, None) and not cache_a.recent()
    assert list(cache_b.recent()) == [b] and csv_bytes(cache_b, b, 0)


def test_tz04_incremental_all_six_actual_selects(cache_a, monkeypatch):
    cache_a.catalog(sync=True)
    original = cache_a.source._execute_report
    calls = {}

    def observe(cur, query, ranges, limit):
        calls[query.id] = ranges
        return original(cur, query, ranges, limit)

    monkeypatch.setattr(cache_a.source, '_execute_report', observe)
    run = cache_a.run(DAILY, [1], day(1), day(3))
    assert all(item['row_count'] > 0 for item in cache_a.open(run)['items'])
    assert calls == dict.fromkeys(DAILY, [(1, day(1), day(3))])
    calls.clear()
    cache_a.run(DAILY, [1], day(2), day(5))
    assert calls == dict.fromkeys(DAILY, [(1, day(4), day(5))])
    calls.clear()
    cache_a.run(DAILY, [1], day(2), day(5))
    cache_a.run(DAILY, [1], day(3), day(4))
    assert not calls


def test_configuration_errors_and_no_runtime_ddl(cache_a, admin, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setenv('HUB_CACHE_SCHEMA', 'hub_cache_not_deployed')
        with pytest.raises(ValueError, match='не развёрнута'):
            Store(Source()).catalog()
        patch.setenv('PGUSER', 'other_fact_reader')
        patch.setenv('HUB_CACHE_SCHEMA', cache_a._cache.schema)
        with pytest.raises(ValueError, match='не соответствует'):
            Store(Source()).catalog()
    metadata = sql.SQL('UPDATE {}.metadata SET version=%s').format(sql.Identifier(cache_a._cache.schema))
    admin.execute(metadata, (987,))
    try:
        with pytest.raises(ValueError, match='Несовместимая версия'):
            cache_a.catalog(sync=True)
    finally:
        admin.execute(metadata, (SCHEMA_VERSION,))
    assert cache_a.catalog() == ([], None, None)


def test_imported_template_lifecycle_and_exact_projection(cache_a, cache_b, monkeypatch):
    cache_a.catalog(sync=True)
    definition = b'SELECT hub_id, metric_date, shipments, revenue FROM metrics_daily'
    execute = cache_a.source._execute_report
    calls = []

    def observe(cur, query, ranges, limit):
        calls.append((query.id, ranges))
        return execute(cur, query, ranges, limit)

    monkeypatch.setattr(cache_a.source, '_execute_report', observe)
    qid = cache_a.register_import(definition, 'sliced.sql')
    assert cache_a.register_import(definition + b';', 'duplicate.sql') == qid
    assert Store(Source()).imported_templates()[qid].name == 'sliced'
    assert qid not in cache_b.imported_templates() and not calls and not cache_a.recent()
    first = cache_a.run([qid, *SHIP], [1], day(1), day(3))
    columns = ['revenue', 'metric_date']
    calls.clear()
    projected = cache_a.run([qid, *SHIP], [1], day(1), day(3), columns={qid: columns})
    assert not calls
    assert list(cache_a.open(first)['items'][0]['table']) == ['hub_id', 'metric_date', 'shipments', 'revenue']
    assert list(cache_a.open(projected)['items'][0]['table']) == columns
    projection_csv = csv_bytes(cache_a, projected, 0)
    assert projection_csv.decode('utf-8-sig').splitlines()[0] == ','.join(columns)
    with ZipFile(BytesIO(zip_bytes(cache_a, projected))) as archive:
        assert archive.read(f'{qid}.csv') == projection_csv
    repeated = cache_a.rerun(projected)
    assert cache_a.recent()[repeated]['items'][0]['columns'] == columns
    assert not calls
    cache_a.run([qid, *SHIP], [1], day(2), day(5), columns={qid: columns})
    assert calls == [(qid, [(1, day(2), day(5))]), (SHIP[0], [(1, day(4), day(5))])]
    cache_a.archive_import(qid)
    assert qid not in cache_a.imported_templates()
    with pytest.raises(ValueError, match='архивирован'):
        cache_a.rerun(projected)
    with monkeypatch.context() as patch:
        def unexpected(*args):
            pytest.fail('Импортированный снимок не должен разбирать SQL повторно.')
        patch.setattr('analytics_app.store.compile_import', unexpected)
        assert csv_bytes(cache_a, projected, 0) == projection_csv
    cache_a.refresh([1], day(3), day(3))
    with pytest.raises(ValueError, match='пересчёт'):
        csv_bytes(cache_a, projected, 0)
    new_id = cache_a.register_import(definition, 'sliced.sql')
    assert new_id != qid
    for _ in range(20):
        cache_a.run([new_id], [1], day(2), day(5))
    assert first not in cache_a.recent() and new_id in cache_a.imported_templates()
    cache_a.clear()
    assert new_id in cache_a.imported_templates()
    cache_a.archive_import(new_id)


def test_imported_aggregate_and_failed_revalidation(cache_a, admin, monkeypatch):
    cache_a.catalog(sync=True)
    source = cache_a.source
    text = b'''SELECT m.hub_id, COUNT(*) AS n, SUM(m.shipments) AS volume,
              AVG(m.revenue) AS avg_revenue, MIN(m.metric_date) AS first_day
              FROM metrics_daily AS m JOIN hubs AS h ON m.hub_id = h.hub_id
              WHERE m.metric_date >= DATE '2024-01-02' AND h.region <> 'not a region%'
              GROUP BY m.hub_id'''
    qid = cache_a.register_import(text, 'aggregates.sql')
    try:
        run = cache_a.run([qid], [1], day(1), day(3))
        row, = cache_a.open(run)['items'][0]['table'].itertuples(index=False, name=None)
        assert row[0:2] == (1, 6) and type(row[2]) is int and type(row[3]) is Decimal and row[4] == day(2)
        admin.execute(sql.SQL('UPDATE {}.imported_templates SET definition=%s WHERE id=%s')
                      .format(sql.Identifier(cache_a._cache.schema)), ('SELECT * FROM hubs', qid))
        assert isinstance(cache_a.imported_templates()[qid], str)
        with monkeypatch.context() as patch:
            patch.setattr(source, 'execute_batch', lambda *args, **kwargs: pytest.fail('Источник вызван'))
            with pytest.raises(ValueError, match='не соответствует действующему контракту'):
                cache_a.rerun(run)
        assert csv_bytes(cache_a, run, 0) and cache_a.run(SHIP, [1], day(1), day(3))
    finally:
        cache_a.archive_import(qid)


def test_source_login_denial_keeps_history_and_covered_reports(cache_a, admin):
    cache_a.catalog(sync=True)
    run = cache_a.run(SHIP, [1], day(1), day(3))
    reader = cache_a.source.role
    change = sql.SQL('ALTER ROLE {} ').format(sql.Identifier(reader))
    admin.execute(change + sql.SQL('NOLOGIN'))
    try:
        unavailable = Store(Source())  # A fresh source pool cannot reuse an authenticated session.
        assert csv_bytes(unavailable, run, 0)
        assert unavailable.run(SHIP, [1], day(2), day(3))
        with pytest.raises(ValueError, match='Не удалось прочитать данные PostgreSQL'):
            unavailable.run(SHIP, [1], day(3), day(4))
    finally:
        admin.execute(change + sql.SQL('LOGIN'))


def _process_run(messages, entered=None, release=None, starting=None):
    class ObservedSource(Source):
        def execute_batch(self, requested, **kwargs):
            messages.put(('facts', None))
            if entered is not None:
                entered.set()
                if not release.wait(10):
                    raise AssertionError('test did not release first process')
            return super().execute_batch(requested, **kwargs)

    try:
        store = Store(ObservedSource())
        store.catalog()
        if starting is not None:
            starting.set()
        messages.put(('run', store.run(SHIP, [1], day(1), day(3))))
    except Exception as exc:
        messages.put(('error', str(exc)))


def test_process_dedup_independent_installation_and_bounded_wait(cache_a, cache_b):
    cache_a.catalog(sync=True)
    cache_b.catalog(sync=True)
    earlier = cache_a.run(SHIP, [1], day(10), day(11))
    ctx = multiprocessing.get_context('spawn')
    messages = ctx.Queue()
    entered, release, starting = (ctx.Event() for _ in range(3))
    first = ctx.Process(target=_process_run, args=(messages, entered, release))
    second = ctx.Process(target=_process_run, args=(messages, None, None, starting))
    first.start()
    try:
        assert entered.wait(10)
        assert csv_bytes(cache_a, earlier, 0)
        assert cache_b.run(SHIP, [1], day(1), day(3))
        before = monotonic()
        with pytest.raises(ValueError, match='Другая операция'):
            cache_a.refresh([1], day(1), day(1))
        assert 1.7 <= monotonic() - before < 3.5
        second.start()
        assert starting.wait(5)
    finally:
        release.set()
        for proc in (first, second):
            if proc.pid is not None:
                proc.join(10)
                if proc.is_alive():
                    proc.terminate()
                    proc.join(5)
    assert first.exitcode == second.exitcode == 0
    results = [messages.get(timeout=2) for _ in range(3)]
    assert sum(kind == 'facts' for kind, _ in results) == 1
    assert len({value for kind, value in results if kind == 'run'}) == 2


def test_lost_lock_session_cannot_publish_and_store_recovers(cache_a, admin, monkeypatch):
    cache_a.catalog(sync=True)
    transaction = cache_a._cache.transaction
    backend = []

    @contextmanager
    def track(conn, **kwargs):
        if kwargs.get('key') and kwargs['readonly']:
            backend.append(conn.get_backend_pid())
        with transaction(conn, **kwargs) as cur:
            yield cur

    execute = cache_a.source.execute_batch

    def break_session(requested, **kwargs):
        result = execute(requested, **kwargs)
        admin.execute('SELECT state, xact_start FROM pg_stat_activity WHERE pid=%s', (backend[-1],))
        assert admin.fetchone() == ('idle', None)
        admin.execute('SELECT pg_terminate_backend(%s, 5000)', (backend[-1],))
        assert admin.fetchone() == (True,)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(cache_a._cache, 'transaction', track)
        patch.setattr(cache_a.source, 'execute_batch', break_session)
        with pytest.raises(ValueError, match='Кэш PostgreSQL недоступен'):
            cache_a.run(SHIP, [1], day(1), day(3))
    assert not cache_a.recent()
    result = cache_a.run(SHIP, [1], day(1), day(3))
    assert cache_a.open(result)['items'][0]['ranges']


def test_started_snapshot_survives_clear_but_new_export_does_not(cache_a):
    cache_a.catalog(sync=True)
    run = cache_a.run(SHIP, [1], day(1), day(3))
    with cache_a.snapshot(run, full=True) as (info, read_item):
        cache_a.clear()
        assert len(read_item(info['items'][0])) == 9
    with pytest.raises(ValueError, match='больше недоступна'):
        csv_bytes(cache_a, run, 0)
