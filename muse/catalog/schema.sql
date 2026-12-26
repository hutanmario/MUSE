-- Exclusiv schema MUSE. Niciun DROP/TRUNCATE și nicio scriere în public.
CREATE SCHEMA IF NOT EXISTS muse;

CREATE TABLE IF NOT EXISTS muse.artwork (
    artwork_id text PRIMARY KEY,
    source text NOT NULL CHECK (source = 'cma'),
    external_id bigint NOT NULL CHECK (external_id > 0),
    accession_number text NOT NULL,
    title text,
    artist_display text,
    date_display text,
    date_start integer,
    date_end integer,
    artwork_type text NOT NULL,
    license text NOT NULL CHECK (license = 'CC0'),
    source_url text NOT NULL,
    metadata jsonb NOT NULL,
    metadata_sha256 text NOT NULL CHECK (length(metadata_sha256) = 64),
    UNIQUE (source, external_id),
    CHECK (date_start IS NULL OR date_end IS NULL OR date_start <= date_end)
);

CREATE TABLE IF NOT EXISTS muse.media_asset (
    artwork_id text NOT NULL REFERENCES muse.artwork(artwork_id),
    profile text NOT NULL,
    sha256 text NOT NULL CHECK (length(sha256) = 64),
    bytes bigint NOT NULL CHECK (bytes > 0),
    width integer NOT NULL CHECK (width > 0),
    height integer NOT NULL CHECK (height > 0),
    local_path text NOT NULL,
    s3_bucket text NOT NULL,
    s3_key text NOT NULL CHECK (s3_key LIKE 'muse/collection/cma/%'),
    source_url text NOT NULL,
    provenance jsonb NOT NULL,
    PRIMARY KEY (artwork_id, profile, sha256)
);

CREATE TABLE IF NOT EXISTS muse.collection (
    corpus_id text PRIMARY KEY,
    selection_sha256 text NOT NULL CHECK (length(selection_sha256) = 64),
    target_count integer NOT NULL CHECK (target_count > 0),
    source text NOT NULL,
    media_profile text NOT NULL
);

CREATE TABLE IF NOT EXISTS muse.collection_item (
    corpus_id text NOT NULL REFERENCES muse.collection(corpus_id),
    position integer NOT NULL CHECK (position > 0),
    artwork_id text NOT NULL,
    profile text NOT NULL,
    sha256 text NOT NULL,
    PRIMARY KEY (corpus_id, artwork_id),
    UNIQUE (corpus_id, position),
    FOREIGN KEY (artwork_id, profile, sha256)
        REFERENCES muse.media_asset(artwork_id, profile, sha256)
);

CREATE TABLE IF NOT EXISTS muse.catalog_import (
    import_id text PRIMARY KEY,
    corpus_id text NOT NULL REFERENCES muse.collection(corpus_id),
    manifest_sha256 text NOT NULL CHECK (length(manifest_sha256) = 64),
    imported_count integer NOT NULL CHECK (imported_count > 0),
    verified_at timestamptz NOT NULL DEFAULT now()
);
