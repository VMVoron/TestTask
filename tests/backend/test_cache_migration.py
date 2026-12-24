import os
import shutil
import subprocess
from contextlib import closing
from datetime import date
from pathlib import Path
from uuid import uuid4

import psycopg2
import pytest
from psycopg2 import sql
from psycopg2.extras import Json

from analytics_app import cache_db
from analytics_app.export import csv_bytes
from analytics_app.queries import load_catalog
from analytics_app.source import Source
from analytics_app.store import Store

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[2]


def test_cache_migration_preserves_v1_history_and_is_atomic(monkeypatch):
    psql = os.getenv('HUB_TEST_PSQL') or shutil.which('psql')
    if not psql:
        pytest.skip('psql is required for migration acceptance')
    source = Source()
    endpoint = source.endpoint()
    schema = f'hub_cache_test_{uuid4().hex}'
    identifier = sql.Identifier(schema)
    admin = os.environ['HUB_TEST_ADMIN_PGUSER']
    password = os.getenv('HUB_TEST_ADMIN_PGPASSWORD', '')
    cache_role = os.environ['HUB_CACHE_PGUSER']
    neighbor = sql.Identifier(os.environ['HUB_CACHE_PGUSER_B'])

    def apply(script, *args):
        return subprocess.run([psql, '-X', '-h', endpoint['host'], '-p', endpoint['port'],
                               '-U', admin, '-d', endpoint['dbname'], '-v', f'cache_schema={schema}',
                               '-v', f'cache_role={cache_role}', '-v', f'source_role={source.role}',
                               *args, '-f', str(ROOT / 'sql' / 'cache' / script)],
                              env=dict(os.environ, PGPASSWORD=password, PGCLIENTENCODING='UTF8'),
                              capture_output=True, timeout=30)

    with closing(psycopg2.connect(**endpoint, user=admin, password=password)) as conn, conn.cursor() as cur:
        conn.autocommit = True

        def execute(query, params=None):
            cur.execute(sql.SQL(query).format(s=identifier, other=neighbor), params)

        try:
            assert apply('001_init.sql', '-v', 'lock_key=392391071634').returncode == 0
            monkeypatch.setenv('HUB_CACHE_SCHEMA', schema)
            store = Store(source)
            for operation in (store.recent, lambda: store.catalog(sync=True)):
                with pytest.raises(ValueError, match='нужна миграция'):
                    operation()
            qid = 'daily_shipments'
            version = load_catalog()[qid].version
            when = date(2024, 1, 1)
            payload = Json([1, [[1, when.isoformat(), 'test', 12]]])
            execute('INSERT INTO {s}.snapshots (generation,query_id,version,hubs,lo,hi,row_count,payload,preview) '
                    'VALUES (1,%s,%s,ARRAY[1],%s,%s,1,%s,%s) RETURNING id',
                    (qid, version, when, when, payload, payload))
            snap, = cur.fetchone()
            info = Json(dict(ids=[1], start=when.isoformat(), end=when.isoformat(),
                             items=[dict(id=qid, name='test', version=version)], status='готов'))
            execute('INSERT INTO {s}.history(info) VALUES (%s) RETURNING id', (info,))
            run, = cur.fetchone()
            execute('INSERT INTO {s}.history_items VALUES (%s,0,%s)', (run, snap))

            # A foreign default grant makes 002 fail after the DDL; both changes must roll back.
            execute('ALTER DEFAULT PRIVILEGES IN SCHEMA {s} GRANT SELECT ON TABLES TO {other}')
            failed = apply('002_imported_templates.sql')
            assert failed.returncode != 0 and b'Unexpected default privileges' in failed.stderr
            execute('SELECT version FROM {s}.metadata')
            assert cur.fetchone() == (1,)
            cur.execute('SELECT to_regclass(%s), EXISTS (SELECT FROM information_schema.columns '
                        'WHERE table_schema=%s AND table_name=%s AND column_name=%s)',
                        (f'{schema}.imported_templates', schema, 'snapshots', 'import_contract'))
            assert cur.fetchone() == (None, False)

            execute('ALTER DEFAULT PRIVILEGES IN SCHEMA {s} REVOKE SELECT ON TABLES FROM {other}')
            migrated = apply('002_imported_templates.sql')
            assert migrated.returncode == 0, migrated.stderr.decode('utf-8', errors='replace')
            assert 'columns' not in store.recent()[run]['items'][0]
            assert csv_bytes(store, run, 0).decode('utf-8-sig').splitlines() == [
                'hub_id,metric_date,category,shipments', '1,2024-01-01,test,12']
            with monkeypatch.context() as old:
                old.setattr(cache_db, 'SCHEMA_VERSION', 1)
                with pytest.raises(ValueError, match='Несовместимая версия'):
                    store.recent()
        finally:
            execute('DROP SCHEMA IF EXISTS {s} CASCADE')
