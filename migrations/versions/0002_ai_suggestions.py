"""AI review assistant: ai_suggestions table and AI task types for cost_events."""

from alembic import op

revision = "0002"
down_revision = "0001"

TASK_TYPES = "'excel_mapping', 'pdf_extraction', 'ai_review_assist', 'ai_enrichment', 'ai_insights'"

UPGRADE = f"""
CREATE TABLE ai_suggestions (
    id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    issue_id        UUID        NOT NULL REFERENCES issues (id) ON DELETE CASCADE,
    input_hash      TEXT        NOT NULL,
    model_name      TEXT        NOT NULL,
    prompt_version  TEXT        NOT NULL,
    status          TEXT        NOT NULL CHECK (status IN ('ok', 'failed')),
    result          JSONB,
    error_code      TEXT,
    input_tokens    BIGINT,
    output_tokens   BIGINT,
    cost_usd        NUMERIC(12, 8),
    requested_by    TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_ai_suggestions_lookup ON ai_suggestions (issue_id, input_hash, created_at DESC);
ALTER TABLE cost_events DROP CONSTRAINT cost_events_task_type_check;
ALTER TABLE cost_events ADD CONSTRAINT cost_events_task_type_check
    CHECK (task_type IN ({TASK_TYPES}))
"""

DOWNGRADE = """
DROP TABLE ai_suggestions;
DELETE FROM cost_events WHERE task_type NOT IN ('excel_mapping', 'pdf_extraction');
ALTER TABLE cost_events DROP CONSTRAINT cost_events_task_type_check;
ALTER TABLE cost_events ADD CONSTRAINT cost_events_task_type_check
    CHECK (task_type IN ('excel_mapping', 'pdf_extraction'))
"""


def run(script: str) -> None:
    for statement in script.split(";"):
        if statement.strip():
            op.execute(statement)


def upgrade() -> None:
    run(UPGRADE)


def downgrade() -> None:
    run(DOWNGRADE)
