CREATE SCHEMA IF NOT EXISTS jobhunter;

CREATE TABLE IF NOT EXISTS jobhunter.schema_version (
    version integer PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS jobhunter.search_run (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    report_sha256 text NOT NULL UNIQUE,
    imported_at timestamptz NOT NULL DEFAULT now(),
    summary text NOT NULL,
    search_calls integer NOT NULL CHECK (search_calls > 0)
);

CREATE TABLE IF NOT EXISTS jobhunter.lead (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    url text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS jobhunter.recommendation (
    run_id bigint NOT NULL REFERENCES jobhunter.search_run(id),
    lead_id bigint NOT NULL REFERENCES jobhunter.lead(id),
    source_id text NOT NULL,
    title text NOT NULL,
    snippet text NOT NULL,
    retrieved_at timestamptz NOT NULL,
    estimated_published_date text,
    reason text NOT NULL,
    to_verify jsonb NOT NULL,
    PRIMARY KEY (run_id, lead_id),
    UNIQUE (run_id, source_id)
);

CREATE TABLE IF NOT EXISTS jobhunter.feedback (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lead_id bigint NOT NULL REFERENCES jobhunter.lead(id),
    decision text NOT NULL CHECK (decision IN ('interested', 'not_interested')),
    reason text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS jobhunter.company (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL CHECK (length(trim(name)) > 0),
    website text,
    siren text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS jobhunter.company_site (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_id bigint NOT NULL REFERENCES jobhunter.company(id),
    address text,
    city text,
    postal_code text,
    latitude double precision CHECK (latitude BETWEEN -90 AND 90),
    longitude double precision CHECK (longitude BETWEEN -180 AND 180),
    provenance text,
    precision_note text,
    UNIQUE (company_id, id),
    CHECK ((latitude IS NULL) = (longitude IS NULL))
);

CREATE TABLE IF NOT EXISTS jobhunter.application (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_id bigint NOT NULL REFERENCES jobhunter.company(id),
    site_id bigint,
    lead_id bigint REFERENCES jobhunter.lead(id),
    application_type text NOT NULL CHECK (application_type IN ('spontaneous', 'offer')),
    applied_on date NOT NULL,
    status text NOT NULL CHECK (length(trim(status)) > 0),
    notes text,
    next_follow_up date,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (company_id, site_id) REFERENCES jobhunter.company_site(company_id, id),
    CHECK (application_type <> 'offer' OR lead_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS recommendation_lead_idx
    ON jobhunter.recommendation (lead_id, run_id DESC);

CREATE INDEX IF NOT EXISTS feedback_lead_idx
    ON jobhunter.feedback (lead_id, created_at DESC, id DESC);
