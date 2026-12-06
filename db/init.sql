\set ON_ERROR_STOP on
\getenv app_password FTTC_APP_PASSWORD
\getenv migrator_password FTTC_MIGRATOR_PASSWORD

BEGIN;
CREATE ROLE fttc_app LOGIN PASSWORD :'app_password';
CREATE ROLE fttc_migrator LOGIN PASSWORD :'migrator_password';

REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"DBNAME" TO fttc_app, fttc_migrator;
GRANT CREATE ON DATABASE :"DBNAME" TO fttc_migrator;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO fttc_migrator;
COMMIT;
