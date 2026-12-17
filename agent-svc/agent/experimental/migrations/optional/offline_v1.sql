-- Optional extension to schema 16. Install explicitly under the version lock.
CREATE TABLE research_staging.offline_version (
    version integer PRIMARY KEY CHECK (version=1)
);
INSERT INTO research_staging.offline_version VALUES (1);

CREATE TABLE research_staging.offline_captures (
    scope_id uuid NOT NULL,
    research_id uuid NOT NULL,
    capture_id uuid PRIMARY KEY,
    snapshot_id text,
    source_url text NOT NULL CHECK(length(source_url)<=8192),
    final_url text NOT NULL CHECK(length(final_url)<=8192),
    markdown_digest text NOT NULL CHECK(length(markdown_digest)=64),
    html bytea NOT NULL CHECK(octet_length(html) BETWEEN 1 AND 524288),
    digest text NOT NULL CHECK(length(digest)=64),
    staged_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (scope_id,research_id,snapshot_id),
    FOREIGN KEY (scope_id,research_id,snapshot_id)
        REFERENCES research_staging.research_artifact_evidence ON DELETE CASCADE
);

CREATE TABLE research_staging.offline_exports (
    scope_id uuid NOT NULL,
    research_id uuid NOT NULL,
    export_id uuid PRIMARY KEY,
    selection text NOT NULL,
    revision text NOT NULL,
    generation text NOT NULL CHECK(generation IN ('pending','ready','failed')),
    delivery text NOT NULL CHECK(delivery IN ('pending','available','failed')),
    failure text,
    digest text,
    size integer,
    omissions jsonb NOT NULL DEFAULT '[]',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (scope_id,research_id,selection,revision),
    FOREIGN KEY (scope_id,research_id)
        REFERENCES research_staging.research_artifact_sets ON DELETE CASCADE
);

CREATE TABLE research_staging.offline_requests (
    scope_id uuid NOT NULL,
    request_digest text NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT now(),
    payload_digest text NOT NULL,
    job_id uuid NOT NULL,
    export_id uuid NOT NULL REFERENCES research_staging.offline_exports ON DELETE CASCADE,
    PRIMARY KEY(scope_id,request_digest)
);
