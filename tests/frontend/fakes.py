"""In-memory stand-ins for Store, the SQL catalog, and packages in AppTest."""

from dataclasses import dataclass
from datetime import date

import pandas as pd

from analytics_app.sql_import import parse_import

INSTANCES: list = []

LO = date(2024, 1, 1)
HI = date(2025, 12, 31)

HUBS = [
    (1, 'Хаб 1', 'H001', 'Север', 10001, 20001),
    (2, 'Хаб 2', 'H002', 'Юг', 10002, 20002),
    (3, 'Хаб 3', 'H003', 'Север', 10003, 20003),
]


@dataclass
class FakeQuery:
    id: str
    name: str
    mode: str = 'daily'
    version: int = 1
    formatted: str = 'SELECT 1'
    pg: str = 'SELECT 1'
    schema: tuple = (('hub_id', int), ('shipments', int))


CATALOG = {
    'daily_shipments': FakeQuery('daily_shipments', 'Отгрузки по категориям'),
    'daily_returns_rate': FakeQuery('daily_returns_rate', 'Доля возвратов'),
    'period_rating': FakeQuery('period_rating', 'Рейтинг хабов по выручке', mode='period'),
}

PACKAGES = {
    'Дневные показатели': ('daily_shipments', 'daily_returns_rate'),
    'За период': ('period_rating',),
}


class FakeStore:
    def __init__(self):
        self.run_calls = []
        self.removed = []
        self.refreshed = []
        self.cleared = False
        self.synced = False
        self._runs = {}
        self.imports = {}
        self.register_calls = []
        self._next = 1

    def catalog(self, sync=False):
        if sync:
            self.synced = True
        return HUBS, LO, HI

    def catalog_time(self):
        return '2026-01-01T00:00:00'

    def imported_templates(self):
        return dict(self.imports)

    def register_import(self, data, filename):
        query = parse_import(data, filename)
        self.register_calls.append((data, filename))
        qid = f'imported_{len(self.register_calls):032x}'
        self.imports[qid] = query
        return qid

    def run(self, template_ids, ids, start, end, *, columns=None):
        self.run_calls.append((list(template_ids), list(ids), start, end))
        columns = columns or {}
        rid = self._next
        self._next += 1
        self._runs[rid] = {
            'ids': list(ids),
            'start': start,
            'end': end,
            'time': '2026-01-01 12:00',
            'items': [
                {'id': qid, 'name': (CATALOG | self.imports)[qid].name, 'version': 1, 'status': 'cache',
                 'table': pd.DataFrame({'hub_id': [1], 'shipments': [10]}).loc[:, columns.get(qid, ['hub_id', 'shipments'])],
                 'columns': columns.get(qid, ['hub_id', 'shipments']), 'row_count': 10}
                for qid in template_ids
            ],
        }
        return rid

    def recent(self):
        return {rid: dict(run, start=run['start'].isoformat(), end=run['end'].isoformat())
                for rid, run in self._runs.items()}

    def open(self, run_id):
        if run_id not in self._runs:
            raise ValueError('Снимок не найден.')
        return self._runs[run_id]

    def rerun(self, run_id):
        if run_id not in self._runs:
            raise ValueError('Запрос удалён из каталога.')
        run = self._runs[run_id]
        template_ids = [item['id'] for item in run['items']]
        return self.run(template_ids, run['ids'], run['start'], run['end'])

    def refresh(self, ids, start, end):
        self.refreshed.append((list(ids), start, end))

    def clear(self):
        self.cleared = True
        self._runs.clear()

    def remove(self, run_id):
        self.removed.append(run_id)
        self._runs.pop(run_id, None)
