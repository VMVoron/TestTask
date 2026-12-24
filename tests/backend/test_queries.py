import shutil

import pytest

from analytics_app import queries
from analytics_app.store import Store


def test_tz04_sql_safety_rejects_invalid_catalog_before_db(monkeypatch, tmp_path):
    """Повреждение одного из девяти шаблонов блокирует весь запуск до обращения к источнику."""
    root = tmp_path / 'reports'
    shutil.copytree(queries.REPORT_ROOT, root)
    monkeypatch.setattr(queries, 'REPORT_ROOT', root)
    queries._read_catalog.cache_clear()

    class NoDatabase:
        def execute_batch(self, requested):
            pytest.fail('Невалидный каталог открыл PostgreSQL.')

    try:
        (root / 'extra.sql').write_text('SELECT 5', encoding='utf-8')
        valid = queries.load_catalog()
        assert len(valid) == 9
        file = root / 'daily' / 'movements.sql'
        file.write_text('SELECT 1; SELECT 2', encoding='utf-8')
        assert queries.load_catalog() is valid
        queries._read_catalog.cache_clear()
        store = Store(NoDatabase())
        monkeypatch.setattr(store._cache, 'mutation', lambda: pytest.fail('Невалидный каталог открыл кэш.'))
        with pytest.raises(ValueError, match='daily_movements'):
            store.run(['daily_shipments'], [1], None, None)
        file.unlink()
        with pytest.raises(ValueError, match='daily_movements'):
            queries.load_catalog()
    finally:
        queries._read_catalog.cache_clear()


@pytest.mark.parametrize('text', [
    'SELECT * FROM public.hubs', 'SELECT * INTO backup FROM hubs',
    'SELECT * FROM hubs FOR UPDATE', 'SELECT unknown_function(1)', 'SELECT %s',
    'WITH requested AS (SELECT 1) SELECT * FROM hubs', 'SELECT * FROM nonexistent',
])
def test_tz04_sql_safety_rejects_unsupported_forms(text):
    """Встроенный каталог допускает только согласованные формы SQL."""
    with pytest.raises(ValueError):
        queries.validate_sql(text)


def test_tz04_sql_safety_preserves_semicolons_inside_literal():
    """Разделитель внутри строки и комментарий не разделяют один запрос."""
    assert queries.validate_sql("SELECT ';' AS label; -- ok") == "SELECT ';' AS label"


@pytest.mark.parametrize('data', [
    b'{"version":1,"templates":["daily_shipments","unknown"]}',
    b'{"version":1,"version":1,"templates":["daily_shipments"]}',
    b'{"version":true,"templates":["daily_shipments"]}',
    b'{"version":1,"templates":["daily_shipments","daily_shipments"]}',
    b'{"version":1,"templates":[],"sql":"SELECT 1"}', b'\xff',
])
def test_ext_import_selection_rejects_unknown_ids(data):
    """Неверная структура или хотя бы один невалидный ID отклоняет весь файл."""
    with pytest.raises(ValueError):
        queries.parse_selection(data)


def test_ext_import_keeps_selection_order():
    """Смешанный набор возвращает ровно переданные ID в исходном порядке."""
    assert queries.parse_selection(b'{"version":1,"templates":["period_hub_rank","daily_shipments"]}') == [
        'period_hub_rank', 'daily_shipments']


def test_tz04_sql_new_version_never_reuses_previous_snapshot(monkeypatch, tmp_path):
    """После перезапуска семантически изменённый SQL даёт новый отпечаток."""
    root = tmp_path / 'reports'
    shutil.copytree(queries.REPORT_ROOT, root)
    monkeypatch.setattr(queries, 'REPORT_ROOT', root)
    queries._read_catalog.cache_clear()
    try:
        before = queries.load_catalog()['daily_shipments'].version
        file = root / 'daily' / 'shipments.sql'
        file.write_text('SELECT hub_id, metric_date, category, shipments FROM metrics_daily WHERE shipments>0;',
                        encoding='utf-8')
        assert queries.load_catalog()['daily_shipments'].version == before
        queries._read_catalog.cache_clear()
        assert queries.load_catalog()['daily_shipments'].version != before
    finally:
        queries._read_catalog.cache_clear()
