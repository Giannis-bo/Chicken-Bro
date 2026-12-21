-- Existing queued jobs remain immediately eligible. Pending imports retain input only until completion.
ALTER TABLE poe2.jobs ADD COLUMN IF NOT EXISTS retry_at timestamptz;

-- A second request may join an in-flight Web or Chat calculation. Preserve the
-- additional key so its replay remains bound even after that job finishes.
CREATE TABLE IF NOT EXISTS poe2.job_replays (
    user_id uuid NOT NULL REFERENCES identity.users(id) ON DELETE CASCADE,
    request_key text NOT NULL CHECK (char_length(request_key) BETWEEN 1 AND 128),
    job_id uuid NOT NULL REFERENCES poe2.jobs(id) ON DELETE CASCADE,
    request_hash text NOT NULL CHECK (char_length(request_hash) = 64),
    PRIMARY KEY (user_id, request_key)
);
CREATE INDEX IF NOT EXISTS poe2_job_replays_job_idx ON poe2.job_replays(job_id);
GRANT SELECT, INSERT ON poe2.job_replays TO wow_app;

CREATE TABLE IF NOT EXISTS poe2.build_import_requests (
    id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES identity.users(id) ON DELETE CASCADE,
    request_key text NOT NULL CHECK (char_length(request_key) BETWEEN 1 AND 128),
    request_hash text NOT NULL CHECK (char_length(request_hash) = 64),
    status text NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved','queued','running','failed','succeeded')),
    payload jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    retry_at timestamptz,
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 3),
    public_error_code text NOT NULL DEFAULT '',
    claim_id uuid,
    lease_expires_at timestamptz,
    build_id uuid REFERENCES poe2.builds(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, request_key),
    CHECK ((claim_id IS NULL) = (lease_expires_at IS NULL)),
    CHECK ((status = 'succeeded') = (build_id IS NOT NULL)),
    CHECK ((status IN ('queued','running')) = (payload IS NOT NULL)),
    CHECK (status = 'reserved' OR ((status = 'running') = (claim_id IS NOT NULL)))
);
CREATE INDEX IF NOT EXISTS poe2_build_import_claim_idx
    ON poe2.build_import_requests(created_at,id) WHERE status IN ('queued','running');
CREATE INDEX IF NOT EXISTS poe2_build_import_requests_build_idx
    ON poe2.build_import_requests(build_id) WHERE build_id IS NOT NULL;

GRANT SELECT, INSERT, UPDATE ON poe2.build_import_requests TO wow_app;
