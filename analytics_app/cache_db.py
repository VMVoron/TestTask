"""One PostgreSQL connection per cache operation; session lock for writers."""

import os
import re
from contextlib import contextmanager
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep

import psycopg2
import psycopg2.errors as pg_errors
from psycopg2 import extensions, sql
from psycopg2.extras import execute_values
from psycopg2.pool import ThreadedConnectionPool

CACHE_ERROR = 'Кэш PostgreSQL недоступен. Проверьте подключение и права доступа.'
CONFIG_ERROR = 'Схема кэша PostgreSQL не развёрнута или недоступна роли кэша.'
BUSY = 'Другая операция с отчётами или кэшем выполняется. Повторите позже.'
COMMIT_UNKNOWN = 'Итог записи в кэш неизвестен. Обновите страницу и проверьте историю или состояние кэша.'
SCHEMA_VERSION = 2
WAIT = 2
IDLE = extensions.TRANSACTION_STATUS_IDLE


class Statements:
    def __init__(self, cursor, schema):
        self.cursor = cursor
        self.schema = schema

    def execute(self, statement, params=None):
        self.cursor.execute(sql.SQL(statement).format(schema=self.schema), params)
        return self.cursor

    def insert_values(self, statement, rows):
        execute_values(self.cursor, sql.SQL(statement).format(schema=self.schema), rows, page_size=256)


class CacheDatabase:
    def __init__(self, source):
        self.source = source
        self.schema = os.getenv('HUB_CACHE_SCHEMA', '')
        self.role = os.getenv('HUB_CACHE_PGUSER')
        self._password = os.getenv('HUB_CACHE_PGPASSWORD')
        self._pool = None
        self._pool_lock = Lock()
        # Waiting writers cannot consume the two read slots.
        self._reads = BoundedSemaphore(2)
        self._writes = BoundedSemaphore(2)

    def _get_pool(self):
        if not re.fullmatch(r'hub_cache_[a-z0-9_]{1,53}', self.schema):
            raise ValueError('Укажите допустимую схему кэша PostgreSQL в HUB_CACHE_SCHEMA.')
        if not self.role or not self._password or not self.source.role or self.role == self.source.role:
            raise ValueError('Укажите отдельные реквизиты роли кэша PostgreSQL и роль источника.')
        if self._pool is None:
            with self._pool_lock:
                if self._pool is None:
                    self._pool = ThreadedConnectionPool(
                        1, 4, **self.source.endpoint(), user=self.role, password=self._password,
                        connect_timeout=2, options='-c search_path=pg_catalog -c statement_timeout=120000 '
                        '-c lock_timeout=2000 -c idle_in_transaction_session_timeout=120000',
                    )
        return self._pool

    def _metadata(self, db):
        try:
            row = db.execute('SELECT version, source_role, lock_key, session_user, current_user '
                             'FROM {schema}.metadata WHERE singleton').fetchone()
        except (pg_errors.UndefinedTable, pg_errors.InvalidSchemaName,
                pg_errors.InsufficientPrivilege, pg_errors.UndefinedColumn):
            raise ValueError(CONFIG_ERROR) from None
        if row and row[0] == 1:
            raise ValueError('Кэш PostgreSQL версии 1: нужна миграция 002_imported_templates.sql. '
                             'Обратитесь к администратору.')
        if not row or row[0] != SCHEMA_VERSION:
            raise ValueError('Несовместимая версия схемы кэша PostgreSQL. Обратитесь к администратору.')
        if row[1] != self.source.role or row[3:] != (self.role, self.role):
            raise ValueError('Роль источника или кэша не соответствует настройке установки PostgreSQL.')
        return row[2]

    @staticmethod
    def _idle(conn):
        if conn.closed or conn.info.transaction_status == extensions.TRANSACTION_STATUS_UNKNOWN:
            return False
        if conn.info.transaction_status != IDLE:
            try:
                conn.rollback()
            except psycopg2.Error:
                return False
        return not conn.closed and conn.info.transaction_status == IDLE

    @contextmanager
    def _checkout(self, *, write=False, deadline):
        slots = self._writes if write else self._reads
        if not slots.acquire(timeout=max(0, deadline - monotonic())):
            raise ValueError(BUSY if write else CACHE_ERROR)
        try:
            pool = self._get_pool()
            conn = pool.getconn()
            discard = False
            try:
                # The caller can mark a connection as not safe to reuse.
                lease = [conn, False]
                yield lease
            except (psycopg2.InterfaceError, psycopg2.OperationalError):
                discard = True
                raise
            finally:
                pool.putconn(conn, close=discard or lease[1] or not self._idle(conn))
        except psycopg2.Error:
            raise ValueError(CACHE_ERROR) from None
        finally:
            slots.release()

    @contextmanager
    def transaction(self, conn, *, readonly, key=None):
        conn.set_session(readonly=readonly, isolation_level='REPEATABLE READ', autocommit=False)
        with conn.cursor() as cur:
            db = Statements(cur, sql.Identifier(self.schema))
            actual_key = self._metadata(db)
            if key is not None and actual_key != key:
                raise ValueError('Кэш перенастроен. Повторите операцию.')
            yield db
        try:
            conn.commit()
        except psycopg2.Error as exc:
            if not readonly and (not exc.pgcode or exc.pgcode.startswith(('08', '57P0'))):
                conn.close()
                raise ValueError(COMMIT_UNKNOWN) from None
            raise

    @contextmanager
    def read(self):
        with self._checkout(deadline=monotonic() + WAIT) as (conn, _):
            with self.transaction(conn, readonly=True) as db:
                yield db

    @contextmanager
    def mutation(self):
        deadline = monotonic() + WAIT
        with self._checkout(write=True, deadline=deadline) as lease:
            conn = lease[0]
            acquired = False
            attempt_timeout = False
            try:
                conn.autocommit = True
                with conn.cursor() as cur:
                    remaining = int((deadline - monotonic()) * 1000)
                    if remaining <= 0:
                        raise ValueError(BUSY)
                    cur.execute("SELECT set_config('statement_timeout', %s, false)", (str(remaining),))
                    attempt_timeout = True
                    key = self._metadata(Statements(cur, sql.Identifier(self.schema)))
                    while (remaining := int((deadline - monotonic()) * 1000)) > 0:
                        cur.execute("SELECT set_config('statement_timeout', %s, false)", (str(remaining),))
                        lease[1] = True  # A failed round trip cannot confirm whether we hold the lock.
                        cur.execute('SELECT pg_try_advisory_lock(%s::bigint)', (key,))
                        acquired, = cur.fetchone()
                        lease[1] = acquired
                        if acquired:
                            break
                        sleep(min(0.05, max(0, deadline - monotonic())))
                    if not acquired:
                        raise ValueError(BUSY)
                    cur.execute('RESET statement_timeout')
                    attempt_timeout = False
                yield conn, key
            except pg_errors.QueryCanceled:
                if attempt_timeout:
                    raise ValueError(BUSY) from None
                raise
            finally:
                if acquired and self._idle(conn):
                    try:
                        conn.autocommit = True
                        with conn.cursor() as cur:
                            cur.execute('SELECT pg_advisory_unlock(%s::bigint)', (key,))
                            lease[1] = cur.fetchone() != (True,)
                    except psycopg2.Error:
                        lease[1] = True
                if attempt_timeout:
                    lease[1] = True
