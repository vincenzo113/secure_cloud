-- Append-only PostgreSQL role for the Log DB (`events` and `resource_samples`).
-- Run as PostgreSQL superuser / migration admin after running `alembic -n log upgrade head`.
-- The backend application should connect to LOG_DB_URL using `sc_log_writer`.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sc_log_writer') THEN
        CREATE ROLE sc_log_writer LOGIN PASSWORD 'REPLACE_WITH_STRONG_PASSWORD';
    END IF;
END
$$;

REVOKE ALL ON DATABASE log_db FROM PUBLIC;
GRANT CONNECT ON DATABASE log_db TO sc_log_writer;

REVOKE ALL ON SCHEMA public FROM sc_log_writer;
GRANT USAGE ON SCHEMA public TO sc_log_writer;

REVOKE ALL ON TABLE events, resource_samples FROM sc_log_writer;
GRANT INSERT, SELECT ON TABLE events, resource_samples TO sc_log_writer;

GRANT USAGE, SELECT ON SEQUENCE events_id_seq, resource_samples_id_seq TO sc_log_writer;
