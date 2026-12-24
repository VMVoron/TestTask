from datetime import date
from decimal import Decimal
from io import BytesIO
from threading import Event, Thread
from zipfile import ZipFile

import pytest

from analytics_app import export
from analytics_app.source import Source as PostgresSource
from analytics_app.store import Store

pytestmark = pytest.mark.postgres
SHIP = 'daily_shipments'
RATE = 'daily_returns_rate'


def day(number):
    return date(2024, 1, number)


class Source(PostgresSource):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.fail = set()
        self.offline = False

    def catalog(self):
        if self.offline:
            raise ValueError('Источник недоступен.')
        return [(1, 'Хаб 1', 'H001', 'Север', 10001, 20001),
                (2, 'Хаб 2', 'H002', 'Юг', 10002, 20002)], day(1), day(31)

    def execute_batch(self, pending, *, selection=None):
        self.calls.append({query.id: set(pairs) for query, pairs in pending.items()})
        if self.offline:
            raise ValueError('Источник недоступен.')
        result = {}
        for query, pairs in pending.items():
            if query.id in self.fail:
                result[query.id] = 'Ошибка шаблона.'
                continue
            names = [name for name, _ in query.schema]
            rows = []
            for hub, when in sorted(pairs):
                if (hub, when) == (1, day(15)):
                    continue
                columns = dict(hub_id=hub, metric_date=when, category='\x01 =formula',
                               shipments=10, return_rate=None if when == day(16) else Decimal('0.200000000000000001'))
                rows.append(tuple(columns[name] for name in names))
            result[query.id] = rows
        return result


@pytest.fixture
def service():
    source = Source()
    store = Store(source)
    store.clear()
    assert store.catalog() == ([], None, None)
    store.catalog(sync=True)
    try:
        yield store, source
    finally:
        store.clear()


def test_tz04_cache_accounts_for_empty_days(service):
    """Пустой день покрыт даже без снимка, Decimal и None восстанавливаются точно."""
    store, source = service
    store.run([SHIP], [1], day(14), day(16))
    run = store.run([SHIP, RATE], [1], day(15), day(16))
    assert source.calls[-1] == {RATE: {(1, day(15)), (1, day(16))}}
    items = store.open(run)['items']
    assert items[0]['row_count'] == 1
    assert items[0]['table'].iloc[0]['metric_date'] == day(16)
    assert items[1]['table'].iloc[0]['return_rate'] is None
    store.run([RATE], [1], day(14), day(16))
    item = store.open(store.run([RATE], [1], day(14), day(14)))['items'][0]
    rate = item['table'].iloc[0]['return_rate']
    assert type(rate) is Decimal and rate == Decimal('0.200000000000000001')
    assert source.calls[-1] == {RATE: {(1, day(14))}}


def test_ext_history_reset_keeps_other_snapshots(service):
    """Сброс делает старую ссылку недействительной и сохраняет соседние снимки."""
    store, source = service
    affected = store.run([SHIP], [1], day(1), day(3))
    neighbor = store.run([SHIP], [1], day(4), day(5))
    other_hub = store.run([SHIP], [2], day(1), day(3))
    count = len(source.calls)
    store.refresh([1], day(3), day(3))
    assert len(source.calls) == count
    new = store.rerun(affected)
    assert source.calls[-1] == {SHIP: {(1, day(3))}}
    with pytest.raises(ValueError, match='пересчёт'):
        export.csv_bytes(store, affected, 0)
    for run in (new, neighbor, other_hub):
        assert export.csv_bytes(store, run, 0)


def test_ext_history_eviction_keeps_shared_snapshot_and_coverage(service):
    """Из 21 запуска первый вытесняется, а общая ссылка и покрытие остаются."""
    store, source = service
    runs = [store.run([SHIP], [1], day(1), day(3)) for _ in range(21)]
    assert len(store.recent()) == 20 and runs[0] not in store.recent()
    assert len(source.calls) == 1
    data = export.csv_bytes(store, runs[-1], 0)
    assert all(export.csv_bytes(store, run, 0) == data for run in runs[1:])
    for run in runs[1:]:
        store.remove(run)
    assert not store.recent()
    store.run([SHIP], [1], day(2), day(3))
    assert len(source.calls) == 1


def test_tz04_cache_partial_failure_retries_only_missing_query(service):
    """Ошибочный шаблон не покрывается, успешный переживает отказ источника."""
    store, source = service
    source.fail.add(RATE)
    run = store.run([SHIP, RATE], [1], day(1), day(2))
    assert store.open(run)['status'] == 'частичный'
    source.offline = True
    partial = store.rerun(run)
    assert 'table' in store.open(partial)['items'][0]
    assert store.open(partial)['items'][1]['error'] == 'Источник недоступен.'
    source.offline = False
    source.fail.clear()
    assert store.open(store.rerun(run))['status'] == 'готов'
    assert source.calls[-1] == {RATE: {(1, day(1)), (1, day(2))}}


def test_ext_export_zip_matches_csv_and_enforces_uncompressed_limit(service, monkeypatch):
    """ZIP содержит те же байты, лимит не обрезает CSV, формулы обезврежены."""
    store, _ = service
    run = store.run([SHIP, RATE], [1], day(1), day(2))
    individual = export.csv_bytes(store, run, 0)
    assert "'\x01 =formula" in individual.decode('utf-8-sig')
    assert export.safe(-2) == -2
    with ZipFile(BytesIO(export.zip_bytes(store, run))) as archive:
        assert archive.namelist() == [f'{SHIP}.csv', f'{RATE}.csv']
        assert archive.read(f'{SHIP}.csv') == individual
    monkeypatch.setattr(export, 'ZIP_LIMIT', len(individual))
    with pytest.raises(ValueError, match='64 МиБ'):
        export.zip_bytes(store, run)


def test_ext_cache_pending_network_does_not_block_snapshot_read(service, monkeypatch):
    """Пока другая вкладка ждёт БД, история и CSV читают предыдущий снимок."""
    store, source = service
    run = store.run([SHIP], [1], day(1), day(2))
    started, release = Event(), Event()
    execute = source.execute_batch
    errors = []

    def paused(pending, **kwargs):
        started.set()
        if not release.wait(5):
            raise AssertionError('Тест не разблокировал запрос.')
        return execute(pending, **kwargs)

    def run_other():
        try:
            store.run([SHIP], [1], day(2), day(3))
        except Exception as exc:
            errors.append(exc)

    monkeypatch.setattr(source, 'execute_batch', paused)
    thread = Thread(target=run_other)
    thread.start()
    try:
        assert started.wait(5)
        assert export.csv_bytes(store, run, 0)
        assert list(store.recent()) == [run]
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive() and not errors


def test_ext_cache_concurrent_runs_deduplicate_missing_pairs(service, monkeypatch):
    """Вторая вкладка повторно ищет покрытие после публикации первой."""
    store, source = service
    entered, release, queued = Event(), Event(), Event()
    original = source.execute_batch
    runs = []

    def execute(pending, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(pending, **kwargs)

    def run():
        queued.set()
        runs.append(store.run([SHIP], [1], day(1), day(3)))

    monkeypatch.setattr(source, 'execute_batch', execute)
    first = Thread(target=run)
    first.start()
    assert entered.wait(5)
    queued.clear()
    second = Thread(target=run)
    second.start()
    try:
        assert queued.wait(2)
    finally:
        release.set()
        first.join(5)
        second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert len(set(runs)) == 2 and len(source.calls) == 1


def test_ext_cache_failed_sync_preserves_previous_generation(service):
    """Неуспешная синхронизация не меняет серверную историю и справочник."""
    store, source = service
    run = store.run([SHIP], [1], day(1), day(3))
    catalog = store.catalog()
    source.offline = True
    with pytest.raises(ValueError, match='недоступен'):
        store.catalog(sync=True)
    assert store.catalog() == catalog
    assert export.csv_bytes(store, run, 0)
    source.offline = False
    store.catalog(sync=True)
    with pytest.raises(ValueError, match='пересчёт'):
        export.csv_bytes(store, run, 0)
