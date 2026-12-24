-- Run as the v1 schema owner after stopping all clients of this installation.
-- Required variables: cache_schema, cache_role, source_role (same as 001).
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_catalog;
SET LOCAL lock_timeout = '5s';
SELECT set_config('hub_deploy.schema', :'cache_schema', true),
       set_config('hub_deploy.cache_role', :'cache_role', true),
       set_config('hub_deploy.source_role', :'source_role', true);

DO $check$
DECLARE
    schema_name text := current_setting('hub_deploy.schema');
    cache_name text := current_setting('hub_deploy.cache_role');
    reader text := current_setting('hub_deploy.source_role');
    installed integer;
    installed_reader text;
    installation_lock bigint;
BEGIN
    IF schema_name !~ '^hub_cache_[a-z0-9_]{1,53}$'
       OR NOT EXISTS (SELECT FROM pg_namespace WHERE nspname = schema_name
                      AND nspowner = (SELECT oid FROM pg_roles WHERE rolname = current_user))
       OR cache_name IN (reader, current_user) OR reader = current_user
       OR NOT EXISTS (SELECT FROM pg_roles WHERE rolname = cache_name AND rolcanlogin
                      AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
       OR EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                  WHERE r.rolname = cache_name) THEN
        RAISE EXCEPTION 'Invalid installation or migration owner';
    END IF;
    EXECUTE format('SELECT lock_key FROM %I.metadata WHERE singleton', schema_name) INTO STRICT installation_lock;
    IF NOT pg_try_advisory_xact_lock(installation_lock) THEN
        RAISE EXCEPTION 'Installation in use; stop its clients before migration';
    END IF;
    EXECUTE format('SELECT version, source_role FROM %I.metadata WHERE singleton FOR UPDATE', schema_name)
        INTO STRICT installed, installed_reader;
    IF installed <> 1 OR installed_reader <> reader
       OR NOT has_schema_privilege(cache_name, schema_name, 'USAGE')
       OR has_schema_privilege(cache_name, schema_name, 'CREATE')
       OR NOT has_table_privilege(cache_name, format('%I.metadata', schema_name), 'SELECT')
       OR NOT has_table_privilege(cache_name, format('%I.snapshots', schema_name), 'INSERT')
       OR has_schema_privilege(reader, schema_name, 'USAGE,CREATE') THEN
        RAISE EXCEPTION 'Expected v1 and its original installation roles';
    END IF;
END
$check$;

CREATE TABLE :"cache_schema".imported_templates (
    id text PRIMARY KEY CHECK (id ~ '^imported_[a-f0-9]{32}$'),
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
    definition text NOT NULL CHECK (octet_length(definition) BETWEEN 1 AND 65536),
    contract_version integer NOT NULL CHECK (contract_version > 0),
    result_schema jsonb NOT NULL CHECK (jsonb_typeof(result_schema) = 'array'),
    archived boolean NOT NULL DEFAULT false,
    definition_key text NOT NULL CHECK (definition_key ~ '^[a-f0-9]{64}$')
);
CREATE UNIQUE INDEX active_imported_definition ON :"cache_schema".imported_templates (definition_key)
    WHERE NOT archived;
ALTER TABLE :"cache_schema".snapshots ADD COLUMN import_contract jsonb;

REVOKE ALL ON :"cache_schema".imported_templates FROM PUBLIC, :"cache_role", :"source_role";
GRANT SELECT, INSERT ON :"cache_schema".imported_templates TO :"cache_role";
GRANT UPDATE (archived) ON :"cache_schema".imported_templates TO :"cache_role";

DO $acl$
BEGIN
    IF EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               CROSS JOIN LATERAL aclexplode(c.relacl) acl
               WHERE n.nspname = current_setting('hub_deploy.schema') AND c.relname = 'imported_templates'
                 AND acl.grantee <> c.relowner
                 AND NOT EXISTS (SELECT FROM pg_roles WHERE oid = acl.grantee
                                 AND rolname = current_setting('hub_deploy.cache_role'))) THEN
        RAISE EXCEPTION 'Unexpected default privileges on the imported catalog';
    END IF;
END
$acl$;

UPDATE :"cache_schema".metadata SET version = 2 WHERE singleton;
COMMIT;
