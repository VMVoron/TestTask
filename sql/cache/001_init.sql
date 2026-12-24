-- Run once with psql as the installation's schema owner (not as either app role).
-- Required variables: cache_schema, cache_role, source_role, lock_key (unique bigint in this database).
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_catalog;
SELECT set_config('hub_deploy.schema', :'cache_schema', true),
       set_config('hub_deploy.cache_role', :'cache_role', true),
       set_config('hub_deploy.source_role', :'source_role', true);

DO $check$
DECLARE
    cache_name text := current_setting('hub_deploy.cache_role');
    reader text := current_setting('hub_deploy.source_role');
BEGIN
    IF current_setting('hub_deploy.schema') !~ '^hub_cache_[a-z0-9_]{1,53}$'
       OR cache_name = reader OR cache_name = current_user OR reader = current_user THEN
        RAISE EXCEPTION 'Invalid scheme or runtime roles; run as a separate owner';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = reader AND rolcanlogin)
       OR NOT EXISTS (SELECT FROM pg_roles WHERE rolname = cache_name AND rolcanlogin
                      AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
       OR EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                  WHERE r.rolname = cache_name) THEN
        RAISE EXCEPTION 'Provision non-privileged login roles before installation';
    END IF;
    IF has_database_privilege(cache_name, current_database(), 'CREATE,TEMPORARY')
       OR EXISTS (SELECT FROM pg_namespace n WHERE has_schema_privilege(cache_name, n.oid, 'CREATE'))
       OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = 'public' AND c.relname IN ('hubs', 'metrics_daily', 'publication_period')
                    AND (has_table_privilege(cache_name, c.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                         OR has_any_column_privilege(cache_name, c.oid, 'SELECT,INSERT,UPDATE,REFERENCES'))) THEN
        RAISE EXCEPTION 'Cache role has effective database, schema, or fact privileges; review ACLs including PUBLIC';
    END IF;
END
$check$;

CREATE SCHEMA :"cache_schema";
REVOKE ALL ON SCHEMA :"cache_schema" FROM PUBLIC;

CREATE TABLE :"cache_schema".metadata (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    version integer NOT NULL,
    source_role text NOT NULL,
    lock_key bigint NOT NULL
);
INSERT INTO :"cache_schema".metadata (version, source_role, lock_key)
VALUES (1, :'source_role', :'lock_key');

CREATE TABLE :"cache_schema".state (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    generation bigint NOT NULL DEFAULT 1,
    revision bigint NOT NULL DEFAULT 1,
    lo date,
    hi date,
    synced timestamptz
);
INSERT INTO :"cache_schema".state DEFAULT VALUES;

CREATE TABLE :"cache_schema".hubs (
    id integer PRIMARY KEY,
    label text NOT NULL,
    code text NOT NULL,
    region text NOT NULL,
    a integer NOT NULL,
    b integer NOT NULL
);
CREATE TABLE :"cache_schema".coverage (
    generation bigint,
    query_id text,
    version text,
    hub_id integer,
    metric_date date,
    payload jsonb NOT NULL,
    PRIMARY KEY (generation, query_id, version, hub_id, metric_date)
);
CREATE TABLE :"cache_schema".snapshots (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    generation bigint NOT NULL,
    query_id text NOT NULL,
    version text NOT NULL,
    hubs integer[] NOT NULL,
    lo date NOT NULL,
    hi date NOT NULL,
    stale boolean NOT NULL DEFAULT false,
    row_count integer NOT NULL,
    payload jsonb NOT NULL,
    preview jsonb NOT NULL
);
CREATE UNIQUE INDEX snapshot_key ON :"cache_schema".snapshots
    (generation, query_id, version, hubs, lo, hi) WHERE NOT stale;
CREATE TABLE :"cache_schema".history (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    info jsonb NOT NULL
);
CREATE TABLE :"cache_schema".history_items (
    run_id bigint REFERENCES :"cache_schema".history ON DELETE CASCADE,
    position integer,
    snapshot_id bigint NOT NULL REFERENCES :"cache_schema".snapshots,
    PRIMARY KEY (run_id, position)
);
CREATE INDEX snapshot_links ON :"cache_schema".history_items (snapshot_id);

REVOKE ALL ON ALL TABLES IN SCHEMA :"cache_schema" FROM PUBLIC, :"cache_role", :"source_role";
REVOKE ALL ON ALL SEQUENCES IN SCHEMA :"cache_schema" FROM PUBLIC, :"cache_role", :"source_role";
GRANT USAGE ON SCHEMA :"cache_schema" TO :"cache_role";
GRANT SELECT ON ALL TABLES IN SCHEMA :"cache_schema" TO :"cache_role";
GRANT UPDATE ON :"cache_schema".state TO :"cache_role";
GRANT INSERT, DELETE ON :"cache_schema".hubs, :"cache_schema".coverage, :"cache_schema".snapshots,
    :"cache_schema".history TO :"cache_role";
GRANT INSERT ON :"cache_schema".history_items TO :"cache_role";
GRANT UPDATE (stale) ON :"cache_schema".snapshots TO :"cache_role";
GRANT USAGE ON SEQUENCE :"cache_schema".snapshots_id_seq, :"cache_schema".history_id_seq TO :"cache_role";

DO $check$
DECLARE
    cache_name text := current_setting('hub_deploy.cache_role');
    reader text := current_setting('hub_deploy.source_role');
    schema_name text := current_setting('hub_deploy.schema');
BEGIN
    IF has_schema_privilege(reader, schema_name, 'USAGE,CREATE')
       OR has_schema_privilege(cache_name, schema_name, 'CREATE')
       OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = schema_name AND c.relkind = 'r'
                    AND (has_table_privilege(reader, c.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                         OR has_table_privilege(cache_name, c.oid, 'TRUNCATE'))) THEN
        RAISE EXCEPTION 'Unexpected effective privileges on the cache; review owner default ACLs';
    END IF;
END
$check$;
COMMIT;
