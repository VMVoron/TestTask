from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from analytics_app.source import Source
from analytics_app.sql_import import compile_import, decode_schema, encode_schema, parse_import


def test_import_join_aggregates_filters_and_fixed_point():
    query = parse_import(b'\xef\xbb\xbf' + b'''-- import example
        SELECT m.hub_id, h.region, COUNT(*) AS n, SUM(m.shipments) AS volume,
               SUM(m.revenue) AS gross, AVG(m.shipments) AS mean,
               MIN(m.metric_date) AS first_day, MAX(m.category) AS category
        FROM metrics_daily AS m INNER JOIN hubs AS h ON m.hub_id = h.hub_id
        WHERE m.metric_date >= DATE '2024-01-02' AND h.region <> 'a''b%'
          AND m.revenue >= 01.25
        GROUP BY m.hub_id, h.region;''', 'aggregate.sql')
    assert query.name == 'aggregate'
    assert query.schema == (('hub_id', int), ('region', str), ('n', int), ('volume', int),
                            ('gross', Decimal), ('mean', Decimal), ('first_day', date), ('category', str))
    assert compile_import(query.pg, query.id, query.name) == query
    assert decode_schema(encode_schema(query.schema)) == query.schema


@pytest.mark.parametrize('definition', [
    'SELECT * FROM metrics_daily',
    'SELECT category FROM metrics_daily',
    'SELECT hub_id, hub_id FROM hubs',
    'SELECT system_a AS hub_id FROM hubs',
    'SELECT hub_id, SUM(region) AS x FROM hubs GROUP BY hub_id',
    'SELECT hub_id, COUNT(*) AS x FROM hubs',
    'SELECT hub_id FROM public.hubs',
    'SELECT hub_id FROM hubs WHERE hub_id = :param',
    "SELECT hub_id FROM hubs WHERE hub_id = '10'",
    'SELECT hub_id FROM hubs WHERE hub_id = 2147483648',
    'SELECT hub_id, COUNT(DISTINCT region) AS n FROM hubs GROUP BY hub_id',
    'SELECT hub_id, LOWER(name) AS label FROM hubs',
    'SELECT hub_id, name::int AS num FROM hubs',
    'SELECT hub_id FROM hubs FOR UPDATE',
    'SELECT hub_id FROM hubs UNION SELECT hub_id FROM metrics_daily',
    'WITH q AS (SELECT hub_id FROM hubs) SELECT hub_id FROM q',
    'SELECT hub_id FROM (SELECT hub_id FROM hubs) AS a',
    'SELECT hub_id FROM hubs; SELECT hub_id FROM hubs',
    'SELECT hub_id FROM hubs;;',
    'SELECT hub_id FROM hubs JOIN metrics_daily ON hubs.hub_id = metrics_daily.hub_id',
    'SELECT hubs.hub_id FROM hubs JOIN metrics_daily ON hubs.hub_id = metrics_daily.shipments',
])
def test_import_rejects_forms_outside_contract(definition):
    with pytest.raises(ValueError, match='Неподдерживаемое определение SQL'):
        parse_import(definition.encode(), 'report.sql')


def test_import_size_and_encoding():
    definition = b'SELECT hub_id FROM hubs'
    assert parse_import(definition.ljust(65536), 'report.SQL')
    for data, name in [(definition.ljust(65537), 'report.sql'), (b'\xff', 'report.sql'),
                       (definition, 'report.txt')]:
        with pytest.raises(ValueError):
            parse_import(data, name)


def test_source_rechecks_import_before_it_sends_report_and_checks_description():
    query = parse_import(b'SELECT hub_id, shipments FROM metrics_daily', 'daily.sql')
    day = date(2024, 1, 2)

    class Cursor:
        calls = []
        description = [SimpleNamespace(name='hub_id', type_code=23),
                       SimpleNamespace(name='shipments', type_code=23)]

        def execute(self, statement, params):
            self.calls.append(params)

        def fetchall(self):
            return [(1, 20)]

    cur = Cursor()
    for bad_query in (replace(query, pg='SELECT * FROM metrics_daily'), replace(query, version='wrong')):
        with pytest.raises(ValueError):
            Source._execute_report(cur, bad_query, [(1, day, day)], 10)
    assert not cur.calls
    assert Source._execute_report(cur, query, [(1, day, day)], 10) == [(1, 20)]
    assert cur.calls == [([1], [day], [day], 10)]
    for description in (('other', 23), ('shipments', 25)):
        cur.description[1] = SimpleNamespace(name=description[0], type_code=description[1])
        with pytest.raises(ValueError, match='Схема результата'):
            Source._execute_report(cur, query, [(1, day, day)], 10)
