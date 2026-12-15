-- Run only against a disposable local Encore database. See README for the command.
\set ON_ERROR_STOP on
BEGIN;
DO $$
BEGIN
    IF current_database() NOT LIKE 'lo\_setup\_check\_%'
       OR inet_server_addr() IS NULL OR NOT (inet_server_addr() <<= '127.0.0.0/8'::inet
                                          OR inet_server_addr() = '::1'::inet) THEN
        RAISE EXCEPTION 'This rehearsal requires a local disposable database';
    END IF;
END $$;

\if :{?require_licensed}
\else
  \set require_licensed false
\endif
\ir insert-reviewed-plans.sql
COMMIT;
