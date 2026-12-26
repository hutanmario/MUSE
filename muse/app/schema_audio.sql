-- M05: additive audio state; original artwork/fashion columns are preserved.
ALTER TABLE muse.app_session ADD COLUMN IF NOT EXISTS active_audio_id uuid;
CREATE TABLE IF NOT EXISTS muse.audio_processing_profile (
 profile_id text PRIMARY KEY, sha256 text NOT NULL, profile jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS muse.audio_upload (
 upload_id uuid PRIMARY KEY, session_id uuid NOT NULL REFERENCES muse.app_session(session_id),
 sha256 text NOT NULL, bytes bigint NOT NULL CHECK(bytes>0 AND bytes<=20971520),
 format text NOT NULL CHECK(format IN ('WAV','MP3')),
 rate integer NOT NULL CHECK(rate BETWEEN 8000 AND 192000),
 channels integer NOT NULL CHECK(channels BETWEEN 1 AND 8), frames bigint NOT NULL CHECK(frames>0),
 local_path text NOT NULL, s3_key text NOT NULL CHECK(s3_key LIKE 'muse/uploads/%'),
 media_type text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_muse_audio_session ON muse.audio_upload(session_id);
