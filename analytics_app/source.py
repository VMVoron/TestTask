"""Fixed, read-only PostgreSQL operations for the local cache."""

import os
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from threading import BoundedSemaphore, Lock
from time import monotonic

import psycopg2
from psycopg2 import extensions, sql
from psycopg2.pool import ThreadedConnectionPool

from .logging_setup import event
from .sql_import import compile_import

Hub = tuple[int, str, str, str, int, int]

_POOL_SIZE = 4
_WAIT_SECONDS = 5
_HUBS = """
    SELECT hub_id, name, code, region, system_a, system_b
    FROM public.hubs ORDER BY hub_id
"""
_PERIOD = "SELECT start_date, end_date FROM public.publication_period"
SLICE = """
    WITH requested AS (
        SELECT * FROM unnest(%s::integer[], %s::date[], %s::date[])
            AS r(hub_id, first_day, last_day)
    ), metrics_daily AS (
        SELECT m.* FROM requested r JOIN public.metrics_daily m
            ON m.hub_id = r.hub_id AND m.metric_date BETWEEN r.first_day AND r.last_day
    ), hubs AS (
        SELECT h.* FROM public.hubs h WHERE h.hub_id IN (SELECT hub_id FROM requested)
    )
"""
QUERY_LIMIT = 250_000
BATCH_LIMIT = 600_000
_UNAVAILABLE = 'Не удалось прочитать данные PostgreSQL. Проверьте подключение и права доступа.'
_COLUMN_OIDS = {int: {20, 21, 23}, str: {25, 1043}, Decimal: {1700}, date: {1082}}


def pair_intervals(pairs):
    result = []
    for hub, day in sorted(pairs):
        if result and result[-1][0] == hub and (day - result[-1][2]).days == 1:
            result[-1] = (hub, result[-1][1], day)
        else:
            result.append((hub, day, day))
    return result


class Source:
    def __init__(self) -> None:
        self._settings = {
            'host': os.getenv('PGHOST', '127.0.0.1'),
            'port': os.getenv('PGPORT', '5432'),
            'dbname': os.getenv('PGDATABASE'),
            'user': os.getenv('PGUSER'),
        }
        self._pool: ThreadedConnectionPool | None = None
        self._password = os.getenv('PGPASSWORD')
        self._tls = os.getenv('PGSSLMODE') or ('prefer' if self._settings['host'] in
                                             {'localhost', '127.0.0.1', '::1'} else 'verify-full')
        self._root_ca = os.getenv('PGSSLROOTCERT')
        self._lock = Lock()
        self._slots = BoundedSemaphore(_POOL_SIZE)

    @property
    def role(self):
        return self._settings['user']

    def endpoint(self):
        settings = {key: self._settings[key] for key in ('host', 'port', 'dbname')}
        if not all(settings.values()):
            raise ValueError('Не заданы параметры PostgreSQL.')
        try:
            port = int(settings['port'])
        except ValueError:
            port = 0
        if ',' in settings['host'] or not 1 <= port <= 65535:
            raise ValueError('Укажите один адрес PostgreSQL и допустимый порт.')
        if settings['host'] not in {'localhost', '127.0.0.1', '::1'} and self._tls != 'verify-full':
            raise ValueError('Для удалённого PostgreSQL требуется PGSSLMODE=verify-full.')
        settings['sslmode'] = self._tls
        if self._root_ca:
            settings['sslrootcert'] = self._root_ca
        return settings

    def _get_pool(self) -> ThreadedConnectionPool:
        with self._lock:
            if self._pool is None:
                if not self.role:
                    raise ValueError('Не заданы параметры PostgreSQL.')
                self._pool = ThreadedConnectionPool(
                    1, _POOL_SIZE, **self.endpoint(), user=self.role,
                    password=self._password, connect_timeout=5,
                    options='-c search_path=pg_catalog -c statement_timeout=30000 '
                            '-c lock_timeout=2000 -c idle_in_transaction_session_timeout=10000',
                )
            return self._pool

    @contextmanager
    def _cursor(self):
        if not self._slots.acquire(timeout=_WAIT_SECONDS):
            raise ValueError('Все соединения с PostgreSQL заняты. Повторите позже.')
        try:
            pool = self._get_pool()
            conn = pool.getconn()
            try:
                conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
                with conn.cursor() as cur:
                    yield cur
                conn.commit()
            finally:
                discard = bool(conn.closed) or conn.info.transaction_status == extensions.TRANSACTION_STATUS_UNKNOWN
                if not discard and conn.info.transaction_status != extensions.TRANSACTION_STATUS_IDLE:
                    try:
                        conn.rollback()
                    except psycopg2.Error:
                        discard = True
                pool.putconn(conn, close=discard)
        except psycopg2.Error:
            raise ValueError(_UNAVAILABLE) from None
        finally:
            self._slots.release()

    def catalog(self) -> tuple[list[Hub], date, date]:
        with self._cursor() as cur:
            cur.execute(_HUBS)
            hubs = cur.fetchall()
            cur.execute(_PERIOD)
            period = cur.fetchone()
        if not period:
            raise ValueError('В PostgreSQL не указан опубликованный период.')
        return hubs, period[0], period[1]

    @staticmethod
    def _execute_report(cur, query, ranges, limit):
        if query.mode == 'imported':
            checked = compile_import(query.pg, query.id, query.name)
            if checked.schema != query.schema or checked.version != query.version:
                raise ValueError('Определение импортированного шаблона не соответствует действующему контракту.')
            query = checked
        # Text columns use C ordering so pandas assembly has the same order.
        kinds = dict(query.schema)
        order = sql.SQL(', ').join(sql.Identifier(name) +
                                   (sql.SQL(' COLLATE "C"') if kinds[name] is str else sql.SQL('')) +
                                   sql.SQL(' NULLS LAST') for name in query.order)
        statement = (sql.SQL(SLICE) + sql.SQL('SELECT * FROM (\n')
                     + sql.SQL(query.pg.replace('%', '%%')) + sql.SQL('\n) AS report ORDER BY ')
                     + order + sql.SQL(' LIMIT %s'))
        cur.execute(statement, (*map(list, zip(*ranges)), limit))
        if (len(cur.description) != len(query.schema) or any(
                col.name != name or col.type_code not in _COLUMN_OIDS[kind]
                for col, (name, kind) in zip(cur.description, query.schema))):
            raise ValueError('Схема результата не соответствует шаблону.')
        return cur.fetchall()

    def execute_batch(self, requested, *, selection=None):
        if not requested:
            return {}
        missing = set().union(*requested.values())
        if (not missing or any(not pairs for pairs in requested.values()) or
                any(type(hub) is not int or type(day) is not date for hub, day in missing)):
            raise ValueError('Некорректные пары для расчёта.')
        if selection is None:
            hubs, days = zip(*missing)
            selection = hubs, min(days), max(days)
        hubs, start, end = selection
        needed_ids = set(hubs)
        if (type(start) is not date or type(end) is not date or start > end
                or any(type(hub) is not int for hub in needed_ids)
                or any(hub not in needed_ids or not start <= day <= end for hub, day in missing)):
            raise ValueError('Некорректный срез для расчёта.')
        output, budget = {}, BATCH_LIMIT
        with self._cursor() as cur:
            event('pg_batch', tables=len(requested), pairs=len(missing))
            deadline = monotonic() + 60
            cur.execute('SELECT hub_id FROM public.hubs WHERE hub_id=ANY(%s::integer[])', (sorted(needed_ids),))
            actual_ids = {row[0] for row in cur.fetchall()}
            cur.execute(_PERIOD)
            period = cur.fetchone()
            if not period or actual_ids != needed_ids or start < period[0] or end > period[1]:
                raise ValueError('Хаб или интервал отсутствует в опубликованных данных.')
            for query, pairs in requested.items():
                ranges = ([(hub, start, end) for hub in sorted(needed_ids)] if query.mode == 'imported'
                          else pair_intervals(pairs))
                remaining = int((deadline - monotonic()) * 1000)
                if remaining <= 0:
                    event('pg_timeout', 'WARNING')
                    output[query.id] = 'Истёк лимит времени пакета PostgreSQL.'
                    continue
                cur.execute('SAVEPOINT report_query')
                try:
                    cur.execute("SELECT set_config('statement_timeout', %s, true)", (str(min(30000, remaining)),))
                    cap = min(budget, QUERY_LIMIT)
                    rows = self._execute_report(cur, query, ranges, cap + 1)
                    if len(rows) > cap:
                        output[query.id] = 'Таблица превышает лимит строк запроса или пакета.'
                    else:
                        output[query.id] = rows
                        budget -= len(rows)
                except ValueError as exc:
                    cur.execute('ROLLBACK TO SAVEPOINT report_query')
                    output[query.id] = str(exc)
                except psycopg2.Error as exc:
                    if (not exc.pgcode or exc.pgcode.startswith(('08', '25', '57P0'))
                            or exc.pgcode in {'40001', '40P01'}):
                        raise
                    cur.execute('ROLLBACK TO SAVEPOINT report_query')
                    if exc.pgcode in {'57014', '55P03'}:
                        event('pg_timeout', 'WARNING')
                    output[query.id] = ('PostgreSQL превысил время выполнения или ожидания блокировки.'
                                       if exc.pgcode in {'57014', '55P03'} else 'PostgreSQL отклонил запрос.')
                cur.execute('RELEASE SAVEPOINT report_query')
        return output
