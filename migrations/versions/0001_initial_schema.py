"""Create the six PDF MVP tables."""

from alembic import op

revision = "0001"
down_revision = None

DDL = """
CREATE TABLE projects (
    id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    ten_du_an       TEXT        NOT NULL,
    ma_du_an        TEXT,
    mo_ta           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_projects_ten_du_an UNIQUE (ten_du_an)
);

CREATE INDEX idx_projects_ten_du_an ON projects (ten_du_an);
CREATE TABLE upload_batches (
    id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID        REFERENCES projects (id) ON DELETE RESTRICT,
    original_filename   TEXT        NOT NULL,
    storage_path        TEXT        NOT NULL,
    media_type          TEXT        NOT NULL,
    file_size_bytes     BIGINT      NOT NULL,
    uploaded_by         TEXT,
    status              TEXT        NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_upload_batches_project_id  ON upload_batches (project_id);
CREATE INDEX idx_upload_batches_status      ON upload_batches (status);
CREATE INDEX idx_upload_batches_created_at  ON upload_batches (created_at DESC);
CREATE TABLE issues (
    -- Metadata
    id                              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id                        UUID        NOT NULL REFERENCES upload_batches (id) ON DELETE RESTRICT,
    project_id                      UUID        NOT NULL REFERENCES projects (id) ON DELETE RESTRICT,

    -- Cột A–T: 20 cột chuẩn
    stt                             INTEGER,
    du_an                           TEXT,
    thoi_gian_ghi_nhan              DATE,
    vi_tri_pham_vi                  TEXT,
    mo_ta_van_de                    TEXT        NOT NULL,
    phan_loai_hang_muc              TEXT,
    phan_loai_mang_viec             TEXT,
    phuong_an_xu_ly                 TEXT,
    canh_bao_loi_lap_noi_bo         BOOLEAN     NOT NULL DEFAULT FALSE,
    canh_bao_loi_lap_lien_du_an     BOOLEAN     NOT NULL DEFAULT FALSE,
    han_xu_ly                       DATE,
    -- canh_bao_qua_han: KHÔNG TẠO CỘT VẬT LÝ
    -- Tính tại query time: han_xu_ly IS NOT NULL AND han_xu_ly < CURRENT_DATE AND (ket_qua_xu_ly IS NULL OR ket_qua_xu_ly = '')
    chi_phi_xu_ly                   NUMERIC(18, 2),
    ket_qua_xu_ly                   TEXT,
    van_de_phat_sinh                TEXT,
    chi_phi_phat_sinh_5_nam         NUMERIC(18, 2),
    danh_gia_muc_do                 TEXT,
    nguyen_nhan_goc_re              TEXT,
    de_xuat_phuong_an               TEXT,
    giai_phap_ngan_chan             TEXT,

    -- Trạng thái duyệt
    needs_review                    BOOLEAN     NOT NULL DEFAULT TRUE,
    review_status                   TEXT        NOT NULL DEFAULT 'pending_review'
                                        CHECK (review_status IN ('pending_review', 'confirmed', 'rejected')),

    -- Nguồn gốc trích xuất (tệp/sheet/dòng)
    source_locator                  JSONB,

    -- Timestamps
    created_at                      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_issues_batch_id        ON issues (batch_id);
CREATE INDEX idx_issues_project_id      ON issues (project_id);
CREATE INDEX idx_issues_review_status   ON issues (review_status);
CREATE INDEX idx_issues_created_at      ON issues (created_at DESC);
CREATE INDEX idx_issues_han_xu_ly       ON issues (han_xu_ly)
    WHERE han_xu_ly IS NOT NULL;
CREATE TABLE mapping_runs (
    id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id        UUID        NOT NULL REFERENCES upload_batches (id) ON DELETE RESTRICT,
    model_name      TEXT        NOT NULL,
    prompt_version  TEXT        NOT NULL,
    mapping_result  JSONB,
    status          TEXT        NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'completed', 'failed')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_mapping_runs_batch_id    ON mapping_runs (batch_id);
CREATE INDEX idx_mapping_runs_status      ON mapping_runs (status);
CREATE INDEX idx_mapping_runs_created_at  ON mapping_runs (created_at DESC);
CREATE TABLE review_events (
    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    issue_id    UUID        NOT NULL REFERENCES issues (id) ON DELETE RESTRICT,
    actor       TEXT        NOT NULL,
    action      TEXT        NOT NULL
                    CHECK (action IN ('confirmed', 'rejected', 'edited')),
    changes     JSONB,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_review_events_issue_id   ON review_events (issue_id);
CREATE INDEX idx_review_events_actor      ON review_events (actor);
CREATE INDEX idx_review_events_created_at ON review_events (created_at DESC);
CREATE TABLE cost_events (
    id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id        UUID        REFERENCES upload_batches (id) ON DELETE SET NULL,
    provider        TEXT        NOT NULL,
    model           TEXT        NOT NULL,
    input_tokens    BIGINT,
    output_tokens   BIGINT,
    cost_usd        NUMERIC(12, 8),
    task_type       TEXT        NOT NULL
                        CHECK (task_type IN ('excel_mapping', 'pdf_extraction')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_cost_events_batch_id    ON cost_events (batch_id);
CREATE INDEX idx_cost_events_created_at  ON cost_events (created_at DESC);
CREATE INDEX idx_cost_events_task_type   ON cost_events (task_type);
"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(statement)


def downgrade() -> None:
    for table in ("review_events", "cost_events", "mapping_runs", "issues",
                  "upload_batches", "projects"):
        op.drop_table(table)
