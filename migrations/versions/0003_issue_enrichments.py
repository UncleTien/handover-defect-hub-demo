"""AI enrichment metadata: issue_enrichments (derived data, one row per attempt per confirmed issue)."""

from alembic import op

revision = "0003"
down_revision = "0002"

UPGRADE = """
CREATE TABLE issue_enrichments (
    id                   UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    issue_id             UUID        NOT NULL REFERENCES issues (id) ON DELETE CASCADE,
    call_id              UUID,
    input_hash           TEXT        NOT NULL,
    model_name           TEXT        NOT NULL,
    prompt_version       TEXT        NOT NULL,
    taxonomy_version     TEXT        NOT NULL,
    status               TEXT        NOT NULL CHECK (status IN ('ok', 'failed')),
    error_code           TEXT,
    topic_code           TEXT,
    secondary_codes      JSONB       NOT NULL DEFAULT '[]'::jsonb,
    classification       TEXT        CHECK (classification IN ('matched', 'other', 'undetermined')),
    evidence_quote       TEXT,
    keywords             JSONB       NOT NULL DEFAULT '[]'::jsonb,
    function_hint        TEXT,
    suggested_topic_text TEXT,
    medical_context      TEXT        CHECK (medical_context IN ('yes')),
    medical_evidence     TEXT,
    medical_source       TEXT        CHECK (medical_source IN ('rule', 'model')),
    activity_stage       TEXT,
    activity_evidence    TEXT,
    input_tokens         BIGINT,
    output_tokens        BIGINT,
    cost_usd             NUMERIC(12, 8),
    requested_by         TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT ck_enrichment_ok_has_topic CHECK (
        status = 'failed' OR (topic_code IS NOT NULL AND classification IS NOT NULL)),
    CONSTRAINT ck_enrichment_medical_has_source CHECK (
        medical_context IS NULL OR medical_source IS NOT NULL),
    CONSTRAINT ck_enrichment_secondary_is_array CHECK (jsonb_typeof(secondary_codes) = 'array'),
    CONSTRAINT ck_enrichment_keywords_is_array CHECK (jsonb_typeof(keywords) = 'array')
);

CREATE INDEX idx_issue_enrichments_issue ON issue_enrichments (issue_id, created_at DESC);
CREATE INDEX idx_issue_enrichments_topic ON issue_enrichments (topic_code) WHERE status = 'ok';
CREATE INDEX idx_issue_enrichments_call ON issue_enrichments (call_id)
"""


def upgrade() -> None:
    for statement in UPGRADE.split(";\n\n"):
        if statement.strip():
            op.execute(statement)


def downgrade() -> None:
    op.drop_table("issue_enrichments")
