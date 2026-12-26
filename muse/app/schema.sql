-- Additive M04 application tables. Catalog tables/public are not altered.
CREATE TABLE IF NOT EXISTS muse.embedding_profile (
 profile_id text PRIMARY KEY, corpus_id text NOT NULL REFERENCES muse.collection(corpus_id),
 artifact_sha256 text NOT NULL, profile jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS muse.art_embedding (
 profile_id text NOT NULL REFERENCES muse.embedding_profile(profile_id),
 artwork_id text NOT NULL REFERENCES muse.artwork(artwork_id),
 media_profile text NOT NULL, media_sha256 text NOT NULL,
 clip vector(512) NOT NULL, hsv real[] NOT NULL CHECK(array_length(hsv,1)=128),
 PRIMARY KEY(profile_id,artwork_id),
 FOREIGN KEY(artwork_id,media_profile,media_sha256) REFERENCES muse.media_asset(artwork_id,profile,sha256)
);
CREATE TABLE IF NOT EXISTS muse.art_search (
 artwork_id text PRIMARY KEY REFERENCES muse.artwork(artwork_id),
 title text, artist text,
 document tsvector GENERATED ALWAYS AS (to_tsvector('simple',coalesce(title,'')||' '||coalesce(artist,''))) STORED
);
CREATE INDEX IF NOT EXISTS idx_muse_art_search_document ON muse.art_search USING gin(document);
CREATE TABLE IF NOT EXISTS muse.app_session (
 session_id uuid PRIMARY KEY, revision integer NOT NULL DEFAULT 0 CHECK(revision>=0),
 current_run_id uuid, active_upload_id uuid,
 created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL DEFAULT now()+interval '24 hours',
 deleted_at timestamptz
);
CREATE TABLE IF NOT EXISTS muse.app_upload (
 upload_id uuid PRIMARY KEY, session_id uuid NOT NULL REFERENCES muse.app_session(session_id),
 source_sha256 text NOT NULL, sha256 text NOT NULL, source_bytes bigint NOT NULL,
 bytes bigint NOT NULL, width integer NOT NULL, height integer NOT NULL,
 local_path text NOT NULL, s3_key text NOT NULL CHECK(s3_key LIKE 'muse/uploads/%'),
 profile text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_muse_upload_session ON muse.app_upload(session_id);
CREATE TABLE IF NOT EXISTS muse.search_request (
 request_id uuid PRIMARY KEY, session_id uuid NOT NULL REFERENCES muse.app_session(session_id),
 revision integer NOT NULL, config jsonb NOT NULL, corpus_id text NOT NULL,
 corpus_sha256 text NOT NULL, profile_id text NOT NULL REFERENCES muse.embedding_profile(profile_id),
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(session_id,revision)
);
CREATE TABLE IF NOT EXISTS muse.search_run (
 run_id uuid PRIMARY KEY, request_id uuid NOT NULL REFERENCES muse.search_request(request_id),
 session_id uuid NOT NULL REFERENCES muse.app_session(session_id), revision integer NOT NULL,
 status text NOT NULL CHECK(status IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED','STALE')),
 stage text NOT NULL, result jsonb, error jsonb, attempts integer NOT NULL DEFAULT 0,
 created_at timestamptz NOT NULL DEFAULT now(), started_at timestamptz, finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS idx_muse_runs_queue ON muse.search_run(created_at) WHERE status='QUEUED';
CREATE INDEX IF NOT EXISTS idx_muse_runs_session ON muse.search_run(session_id,created_at DESC);
