"""Per-template PostgreSQL coverage and immutable report snapshots."""
import json
import re
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pandas as pd
from psycopg2.extras import Json

from .cache_db import CACHE_ERROR, CacheDatabase
from .logging_setup import event, operation, traced
from .queries import load_catalog
from .source import pair_intervals
from .sql_import import CONTRACT_VERSION, compile_import, decode_schema, encode_schema, parse_import

DAY = timedelta(days=1)
PREVIEW = 1000
STALE = 'Нужен пересчёт'
ROW_VERSION = 1
SNAPSHOT_CONTRACT_VERSION = 1
IMPORT_ID = re.compile(r'imported_[a-f0-9]{32}')
IMPORT_INVALID = 'Определение импортированного шаблона не соответствует действующему контракту.'
IMPORT_FIELDS = 'id,name,definition,contract_version,result_schema,archived,definition_key'


def visible_columns(schema, columns):
    names = tuple(name for name, _ in schema)
    if columns is None:
        return names
    if (not isinstance(columns, (tuple, list)) or not columns
            or any(type(name) is not str or name not in names for name in columns)
            or len(set(columns)) != len(columns)):
        raise ValueError('Выберите непустой список доступных колонок без повторов.')
    return tuple(columns)


@dataclass(frozen=True)
class SnapshotView:
    id: str
    schema: tuple
    columns: tuple

    def project(self, data):
        return data.loc[:, list(self.columns)]


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=str)


def row_payload(rows):
    return Json([ROW_VERSION, rows], dumps=dump)


def typed_rows(payload, query):
    kinds = tuple(kind for _, kind in query.schema)

    def restore(kind, value):
        if value is None or (kind in (int, str) and type(value) is kind):
            return value
        if type(value) is str and kind is date:
            return date.fromisoformat(value)
        if type(value) is str and kind is Decimal:
            return Decimal(value)
        raise ValueError

    try:
        version, rows = payload
        if (type(version) is not int or version != ROW_VERSION or not isinstance(rows, list)
                or any(not isinstance(row, list) for row in rows)):
            raise ValueError
        return [tuple(restore(kind, value) for kind, value in zip(kinds, row, strict=True))
                for row in rows]
    except (ValueError, TypeError, ArithmeticError):
        raise ValueError(CACHE_ERROR) from None


def frame(rows, query):
    # Object dtype preserves None, Python dates, and exact Decimal values.
    return pd.DataFrame(rows, columns=[name for name, _ in query.schema], dtype=object)


class Store:
    def __init__(self, source):
        self.source = source
        self._cache = CacheDatabase(source)

    @contextmanager
    def _write(self):
        with self._cache.mutation() as (conn, key):
            with self._cache.transaction(conn, readonly=False, key=key) as db:
                yield db

    @staticmethod
    def _imported(record):
        qid, name, definition, version, schema, archived, definition_key = record
        if archived:
            raise ValueError('Импортированный шаблон архивирован.')
        try:
            if version != CONTRACT_VERSION or not IMPORT_ID.fullmatch(qid):
                raise ValueError
            query = compile_import(definition, qid, name)
            if query.schema != decode_schema(schema) or query.version != definition_key:
                raise ValueError
            return query
        except ValueError:
            raise ValueError(IMPORT_INVALID) from None

    def imported_templates(self):
        with self._cache.read() as db:
            rows = db.execute('SELECT ' + IMPORT_FIELDS + ' FROM {schema}.imported_templates '
                              'WHERE NOT archived ORDER BY name,id').fetchall()
        result = {}
        for row in rows:
            try:
                result[row[0]] = self._imported(row)
            except ValueError as exc:
                result[row[0]] = str(exc)
        return result

    def register_import(self, data, filename):
        query = parse_import(data, filename)
        with self._write() as db:
            record = db.execute('SELECT ' + IMPORT_FIELDS + ' FROM {schema}.imported_templates '
                                'WHERE definition_key=%s AND NOT archived', (query.version,)).fetchone()
            if record:
                existing = self._imported(record)
                if existing.pg != query.pg:
                    raise ValueError(IMPORT_INVALID)
                return existing.id
            qid = f'imported_{uuid4().hex}'
            db.execute('''INSERT INTO {schema}.imported_templates
                (id,name,definition,contract_version,result_schema,definition_key)
                VALUES (%s,%s,%s,%s,%s,%s)''', (qid, query.name, query.pg, CONTRACT_VERSION,
                                              Json(encode_schema(query.schema)), query.version))
            return qid

    def archive_import(self, qid):
        if type(qid) is not str or not IMPORT_ID.fullmatch(qid):
            raise ValueError('Импортированный шаблон недоступен.')
        with self._write() as db:
            row = db.execute('UPDATE {schema}.imported_templates SET archived=true '
                             'WHERE id=%s AND NOT archived RETURNING id', (qid,)).fetchone()
            if row is None:
                raise ValueError('Импортированный шаблон уже архивирован или недоступен.')

    @staticmethod
    def _catalog(db):
        row = db.execute('SELECT lo,hi FROM {schema}.state WHERE singleton').fetchone()
        if row is None:
            raise ValueError(CACHE_ERROR)
        lo, hi = row
        hubs = db.execute('SELECT id,label,code,region,a,b FROM {schema}.hubs ORDER BY id').fetchall()
        return hubs, lo, hi

    @staticmethod
    def _state(db):
        row = db.execute('SELECT generation,revision FROM {schema}.state WHERE singleton').fetchone()
        if row is None:
            raise ValueError(CACHE_ERROR)
        return row

    def catalog(self, sync=False):
        if not sync:
            with self._cache.read() as db:
                return self._catalog(db)
        with operation('sync'), self._cache.mutation() as (conn, key):
            with self._cache.transaction(conn, readonly=True, key=key) as db:
                state = self._state(db)
            hubs, lo, hi = self.source.catalog()
            if not hubs or not lo or not hi or lo > hi:
                raise ValueError('Нет опубликованных данных.')
            with self._cache.transaction(conn, readonly=False, key=key) as db:
                self._check_state(db, state)
                db.execute('DELETE FROM {schema}.hubs')
                db.insert_values('INSERT INTO {schema}.hubs VALUES %s', hubs)
                db.execute('UPDATE {schema}.state SET generation=generation+1, revision=revision+1, '
                           'lo=%s,hi=%s,synced=now()', (lo, hi))
                db.execute('DELETE FROM {schema}.coverage')
                db.execute('UPDATE {schema}.snapshots SET stale=true WHERE NOT stale')
            return hubs, lo, hi

    def catalog_time(self):
        with self._cache.read() as db:
            synced, = db.execute('SELECT synced FROM {schema}.state').fetchone()
            return synced.astimezone(timezone.utc).isoformat(timespec='seconds') if synced else None

    def _selection(self, db, ids, start, end):
        if (type(start) is not date or type(end) is not date or not ids
                or any(type(hub) is not int for hub in ids) or len(set(ids)) != len(ids)):
            raise ValueError('Выберите хабы и даты.')
        hubs, lo, hi = self._catalog(db)
        if lo is None or hi is None:
            raise ValueError('Сначала синхронизируйте справочник хабов.')
        if not set(ids) <= {h[0] for h in hubs} or not lo <= start <= end <= hi:
            raise ValueError('Хабы или даты недоступны. Проверьте выбор.')
        return sorted(ids)

    @traced('reset')
    def refresh(self, ids, start, end):
        with self._write() as db:
            ids = self._selection(db, ids, start, end)
            db.execute('DELETE FROM {schema}.coverage WHERE hub_id=ANY(%s) AND metric_date BETWEEN %s AND %s',
                       (ids, start, end))
            db.execute('UPDATE {schema}.snapshots SET stale=true '
                       'WHERE NOT stale AND lo <= %s AND hi >= %s AND hubs && %s', (end, start, ids))
            db.execute('UPDATE {schema}.state SET revision=revision+1')

    @traced('clear')
    def clear(self):
        with self._write() as db:
            for table in ('history', 'snapshots', 'coverage', 'hubs'):
                db.execute('DELETE FROM {schema}.' + table)
            db.execute('UPDATE {schema}.state SET generation=generation+1,revision=revision+1, '
                       'lo=NULL,hi=NULL,synced=NULL')

    @staticmethod
    def _prune(db):
        db.execute('DELETE FROM {schema}.history WHERE id IN '
                   '(SELECT id FROM {schema}.history ORDER BY id DESC OFFSET 20)')
        db.execute('DELETE FROM {schema}.snapshots s WHERE NOT EXISTS '
                   '(SELECT 1 FROM {schema}.history_items WHERE snapshot_id=s.id)')

    @traced('remove')
    def remove(self, run_id):
        with self._write() as db:
            db.execute('DELETE FROM {schema}.history WHERE id=%s', (run_id,))
            self._prune(db)

    def recent(self):
        with self._cache.read() as db:
            return {i: self._history_info(info) for i, info in db.execute(
                'SELECT id,info FROM {schema}.history ORDER BY id DESC')}

    @staticmethod
    def _history_info(info):
        if not isinstance(info, dict) or not isinstance(info.get('items'), list):
            raise ValueError(CACHE_ERROR)
        return info

    @contextmanager
    def snapshot(self, run_id, *, full=False):
        # All rows for an export are selected under one read snapshot. No writer lock.
        with self._cache.read() as db:
            row = db.execute('SELECT info FROM {schema}.history WHERE id=%s', (run_id,)).fetchone()
            if not row:
                raise ValueError('Запись больше недоступна.')
            run = self._history_info(row[0])
            field = 'payload' if full else 'preview'
            generation, _ = self._state(db)
            links = {position: (sid, count, qid, version, contract)
                     for position, sid, count, qid, version, contract in db.execute('''
                SELECT link.position,s.id,s.row_count,s.query_id,s.version,s.import_contract
                FROM {schema}.history_items link
                JOIN {schema}.snapshots s ON s.id=link.snapshot_id
                WHERE link.run_id=%s AND NOT s.stale AND s.generation=%s''', (run_id, generation))}
            catalog, views = None, {}
            for position, item in enumerate(run['items']):
                item.pop('snapshot_id', None)
                if 'error' in item:
                    continue
                row = links.get(position)
                if row is None or row[2:4] != (item['id'], item['version']):
                    item['error'] = STALE
                    continue
                sid, count, qid, version, contract = row
                if IMPORT_ID.fullmatch(qid):
                    try:
                        if (not isinstance(contract, list) or len(contract) != 2
                                or type(contract[0]) is not int or contract[0] != SNAPSHOT_CONTRACT_VERSION):
                            raise ValueError
                        schema = decode_schema(contract[1])
                    except ValueError:
                        item['error'] = CACHE_ERROR
                        continue
                else:
                    if catalog is None:
                        try:
                            catalog = load_catalog()
                        except ValueError:
                            catalog = {}
                    query = catalog.get(qid)
                    if query is None or query.version != version or contract is not None:
                        item['error'] = STALE
                        continue
                    schema = query.schema
                try:
                    columns = visible_columns(schema, item.get('columns'))
                except ValueError:
                    item['error'] = CACHE_ERROR
                    continue
                views[id(item)] = SnapshotView(qid, schema, columns)
                item['row_count'] = count
                item['snapshot_id'] = sid

            def read_item(item, *, raw=False):
                view = views.get(id(item))
                if view is None:
                    raise ValueError('Нужен пересчёт перед экспортом.')
                payload, = db.execute('SELECT ' + field + ' FROM {schema}.snapshots WHERE id=%s',
                                      (item['snapshot_id'],)).fetchone()
                if raw:
                    return payload, view
                return view.project(frame(typed_rows(payload, view), view))

            yield run, read_item

    def open(self, run_id):
        with self.snapshot(run_id) as (run, read_item):
            for item in run['items']:
                if 'snapshot_id' in item:
                    item['table'] = read_item(item)
            return run

    def rerun(self, run_id):
        with operation('run'), self._cache.mutation() as (conn, key):
            with self._cache.transaction(conn, readonly=True, key=key) as db:
                row = db.execute('SELECT info FROM {schema}.history WHERE id=%s', (run_id,)).fetchone()
                if row is None:
                    raise ValueError('Запись больше недоступна.')
                run = self._history_info(row[0])
                queries = self._resolve(db, [item['id'] for item in run['items']])
                columns = {item['id']: item['columns'] for item in run['items'] if 'columns' in item}
            return self._run(conn, key, queries, run['ids'],
                             date.fromisoformat(run['start']), date.fromisoformat(run['end']), columns)

    @staticmethod
    def _covers(db, generation, query, hubs, lo, hi, *, with_rows=False):
        columns = 'hub_id,metric_date,payload' if with_rows else 'hub_id,metric_date'
        return db.execute('SELECT ' + columns + ''' FROM {schema}.coverage
            WHERE generation=%s AND query_id=%s AND version=%s
              AND hub_id=ANY(%s) AND metric_date BETWEEN %s AND %s''',
                          (generation, query.id, query.version, hubs, lo, hi))

    @classmethod
    def _check_state(cls, db, state):
        if state != cls._state(db):
            raise ValueError('Кэш изменился. Повторите запуск.')

    @staticmethod
    def _validate(query, rows, requested):
        kinds = [kind for _, kind in query.schema]
        names = [name for name, _ in query.schema]
        hub = names.index('hub_id')
        daily = query.mode == 'daily'
        day = names.index('metric_date') if daily else None
        hubs = {h for h, _ in requested}
        for row in rows:
            if (len(row) != len(kinds) or any(value is not None and type(value) is not kind
                    for value, kind in zip(row, kinds)) or row[hub] not in hubs
                    or (daily and (row[hub], row[day]) not in requested)):
                raise ValueError('Источник вернул строки вне контракта шаблона.')
        return hub, day

    @staticmethod
    def _builtins_for(template_ids):
        if (not template_ids or any(type(q) is not str for q in template_ids)
                or len(set(template_ids)) != len(template_ids)):
            raise ValueError('Выберите доступные шаблоны без повторов.')
        return load_catalog() if any(not IMPORT_ID.fullmatch(qid) for qid in template_ids) else {}

    @classmethod
    def _resolve(cls, db, template_ids, catalog=None):
        if catalog is None:
            catalog = cls._builtins_for(template_ids)
        imported = [qid for qid in template_ids if IMPORT_ID.fullmatch(qid)]
        records = {row[0]: row for row in db.execute('SELECT ' + IMPORT_FIELDS +
                   ' FROM {schema}.imported_templates WHERE id=ANY(%s)', (imported,))} if imported else {}
        queries = []
        for qid in template_ids:
            if qid in records:
                queries.append(cls._imported(records[qid]))
            elif qid in catalog:
                queries.append(catalog[qid])
            else:
                raise ValueError('Шаблон недоступен. Проверьте выбор запросов.')
        return queries

    @traced('run')
    def run(self, template_ids, ids, start, end, *, columns=None):
        catalog = self._builtins_for(template_ids)
        with self._cache.mutation() as (conn, key):
            with self._cache.transaction(conn, readonly=True, key=key) as db:
                queries = self._resolve(db, template_ids, catalog)
            return self._run(conn, key, queries, ids, start, end, columns)

    def _run(self, conn, key, queries, ids, start, end, columns):
        if columns is None:
            columns = {}
        if not isinstance(columns, dict) or columns.keys() - {q.id for q in queries}:
            raise ValueError('Выбор колонок не соответствует выбранным шаблонам.')
        projections = {}
        for query in queries:
            try:
                projections[query.id] = visible_columns(query.schema, columns.get(query.id))
            except ValueError as exc:
                raise ValueError(f'{query.name}: {exc}') from None
        with self._cache.transaction(conn, readonly=True, key=key) as db:
            ids = self._selection(db, ids, start, end)
            lo, hi, hubs = start, end, ids
            generation, revision = self._state(db)
            pairs = {(hub, start + i * DAY) for hub in ids for i in range((end-start).days+1)}
            exact, pending = {}, {}
            for query in queries:
                row = db.execute('''SELECT id FROM {schema}.snapshots WHERE generation=%s AND query_id=%s
                    AND version=%s AND hubs=%s AND lo=%s AND hi=%s AND NOT stale''',
                                 (generation, query.id, query.version, hubs, lo, hi)).fetchone()
                if row:
                    exact[query.id] = row[0]
                    continue
                gaps = pairs
                if query.mode == 'daily':
                    covered = self._covers(db, generation, query, hubs, lo, hi)
                    gaps = pairs.difference(covered)
                if gaps:
                    pending[query] = gaps

        # The cache session retains its advisory lock, but not a transaction.
        event('cache_lookup', hits=len(queries)-len(pending), misses=len(pending),
              pairs=sum(map(len, pending.values())))
        try:
            results = self.source.execute_batch(pending, selection=(ids, start, end)) if pending else {}
        except ValueError as exc:
            event('pg_unavailable', 'WARNING')
            results = dict.fromkeys((q.id for q in pending), str(exc))

        items, links = [], []
        with self._cache.transaction(conn, readonly=False, key=key) as db:
            self._check_state(db, (generation, revision))
            for query in queries:
                qid = query.id
                item = dict(id=qid, name=query.name, version=query.version, status='из кэша',
                            columns=projections[qid])
                items.append(item)
                if qid in exact:
                    links.append((len(items)-1, exact[qid]))
                    continue
                gaps = pending.get(query, set())
                rows = results.pop(qid, 'Источник не вернул результат запроса.' if gaps else [])
                if isinstance(rows, str):
                    item['error'] = rows
                    continue
                if gaps:
                    try:
                        hub_col, day_col = self._validate(query, rows, gaps)
                    except ValueError as exc:
                        item['error'] = str(exc)
                        continue
                    item['status'] = ('рассчитано PostgreSQL: недостающие пары' if query.mode == 'daily'
                                      else 'пересчитан весь период')
                    item['ranges'] = pair_intervals(gaps)
                    if query.mode == 'daily':
                        groups = defaultdict(list)
                        for row in rows:
                            groups[row[hub_col], row[day_col]].append(row)
                        db.insert_values('INSERT INTO {schema}.coverage VALUES %s',
                                       ((generation, qid, query.version, h, day, row_payload(groups[h, day]))
                                        for h, day in gaps))
                if query.mode == 'daily':
                    rows = [row for _, _, payload in self._covers(db, generation, query, hubs, lo, hi, with_rows=True)
                            for row in typed_rows(payload, query)]
                    # Preserve multiplicity; sorting matches the fixed outer SQL ORDER BY.
                    if rows:
                        rows = list(frame(rows, query).sort_values(list(query.order), kind='stable')
                                    .itertuples(index=False, name=None))
                contract = (Json([SNAPSHOT_CONTRACT_VERSION, encode_schema(query.schema)])
                            if query.mode == 'imported' else None)
                sid = db.execute('''INSERT INTO {schema}.snapshots
                    (generation,query_id,version,hubs,lo,hi,row_count,payload,preview,import_contract)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
                                 (generation, qid, query.version, hubs, lo, hi, len(rows),
                                   row_payload(rows), row_payload(rows[:PREVIEW]), contract)
                                 ).fetchone()[0]
                links.append((len(items)-1, sid))
            if not links:
                raise ValueError('; '.join(f"{item['name']}: {item['error']}" for item in items))
            info = dict(ids=ids, start=lo, end=hi, items=items, time=now(),
                        status='частичный' if len(links) != len(items) else 'готов')
            run_id = db.execute('INSERT INTO {schema}.history(info) VALUES(%s) RETURNING id',
                                (Json(info, dumps=dump),)).fetchone()[0]
            db.insert_values('INSERT INTO {schema}.history_items VALUES %s', ((run_id, pos, sid) for pos, sid in links))
            self._prune(db)
        event('publish', tables=len(links), errors=len(items)-len(links))
        if len(items) != len(links):
            event('partial', 'WARNING', errors=len(items)-len(links))
        return run_id
