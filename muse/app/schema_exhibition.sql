-- M06 adds durable exhibition state; source catalogs/profiles remain immutable.
CREATE TABLE IF NOT EXISTS muse.exhibition (
 session_id uuid PRIMARY KEY REFERENCES muse.app_session(session_id),
 exhibition_id uuid NOT NULL UNIQUE,
 source_run_id uuid NOT NULL REFERENCES muse.search_run(run_id),
 version integer NOT NULL CHECK(version>0),
 title text NOT NULL CHECK(length(title) BETWEEN 1 AND 100),
 target_count integer NOT NULL CHECK(target_count BETWEEN 6 AND 8),
 coherence double precision NOT NULL CHECK(coherence BETWEEN 0 AND 1),
 items jsonb NOT NULL CHECK(jsonb_typeof(items)='array'),
 profile_id text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now()
);
