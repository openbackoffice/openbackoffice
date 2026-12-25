-- Runs automatically on first container start against an empty postgres_data
-- volume (docker-entrypoint-initdb.d convention — postgres only ever executes
-- this once, when the data directory is first initialized). Creates the
-- second database used by the pytest suite (TEST_DATABASE_URL /
-- conftest.py), so `docker-compose down -v && up -d` no longer needs a manual
-- `CREATE DATABASE brightfuture_test` before tests can run (Session 2.5/2.9
-- onboarding gap).
CREATE DATABASE brightfuture_test;
