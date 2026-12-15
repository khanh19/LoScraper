-- Run manually after release approval, with a verified TLS connection.
-- Default to a rollback rehearsal. Only publish=true commits the edition.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- psql reports the project ref in the direct host or the Supavisor user name.
SELECT current_database() = 'postgres'
   AND (:'HOST' = 'db.nnpkvincsxegdqoiasgk.supabase.co'
        OR (:'HOST' ~ '^[a-z0-9-]+[.]pooler[.]supabase[.]com$'
            AND :'USER' ~ '[.]nnpkvincsxegdqoiasgk$')) AS is_inbox_qa
\gset
\if :is_inbox_qa
\else
    DO $$ BEGIN RAISE EXCEPTION 'Expected the lo-inbox-staging project connection'; END $$;
\endif

\set require_licensed true
\ir insert-reviewed-plans.sql
\if :{?publish}
\else
  \set publish false
\endif
\if :publish
  COMMIT;
\else
  ROLLBACK;
\endif
