-- create_app_user.sql - a limited database account just for the app.
--
-- By default the app logs in as you, and you can do anything (drop tables, etc).
-- This account can only read, add, change, and delete rows. So even if SQL
-- injection ever got through, DROP TABLE users would just fail.
--
-- Run once from the backend folder, with a password you make up:
--   psql -d safebite -v app_password='pick-a-long-password' -f db/create_app_user.sql
-- Then update .env (see SECURITY.md). The password goes in .env only.

CREATE ROLE safebite_app LOGIN PASSWORD :'app_password';

-- connect and see the tables
GRANT CONNECT ON DATABASE safebite TO safebite_app;
GRANT USAGE ON SCHEMA public TO safebite_app;

-- rows only: read, add, change, delete
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO safebite_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO safebite_app;  -- for new row ids

-- same for tables future migrations make
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO safebite_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO safebite_app;

-- no making its own tables
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- the migration bookkeeping table is read-only for the app
REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM safebite_app;
