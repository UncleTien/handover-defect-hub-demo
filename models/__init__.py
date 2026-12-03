from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, Numeric, Text, TIMESTAMP, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Record(Base):
    __abstract__ = True

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=func.now())


class Project(Record):
    __tablename__ = "projects"

    ten_du_an: Mapped[str] = mapped_column(Text, unique=True)
    ma_du_an: Mapped[str | None] = mapped_column(Text)
    mo_ta: Mapped[str | None] = mapped_column(Text)


class UploadBatch(Record):
    __tablename__ = "upload_batches"

    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id"))
    original_filename: Mapped[str] = mapped_column(Text)
    storage_path: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(Text)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger)
    uploaded_by: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="pending")


class Issue(Record):
    __tablename__ = "issues"

    batch_id: Mapped[UUID] = mapped_column(ForeignKey("upload_batches.id"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    stt: Mapped[int | None]
    du_an: Mapped[str | None] = mapped_column(Text)
    thoi_gian_ghi_nhan: Mapped[date | None]
    vi_tri_pham_vi: Mapped[str | None] = mapped_column(Text)
    mo_ta_van_de: Mapped[str] = mapped_column(Text)
    phan_loai_hang_muc: Mapped[str | None] = mapped_column(Text)
    phan_loai_mang_viec: Mapped[str | None] = mapped_column(Text)
    phuong_an_xu_ly: Mapped[str | None] = mapped_column(Text)
    canh_bao_loi_lap_noi_bo: Mapped[bool] = mapped_column(server_default=text("false"))
    canh_bao_loi_lap_lien_du_an: Mapped[bool] = mapped_column(server_default=text("false"))
    han_xu_ly: Mapped[date | None]
    chi_phi_xu_ly: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    ket_qua_xu_ly: Mapped[str | None] = mapped_column(Text)
    van_de_phat_sinh: Mapped[str | None] = mapped_column(Text)
    chi_phi_phat_sinh_5_nam: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    danh_gia_muc_do: Mapped[str | None] = mapped_column(Text)
    nguyen_nhan_goc_re: Mapped[str | None] = mapped_column(Text)
    de_xuat_phuong_an: Mapped[str | None] = mapped_column(Text)
    giai_phap_ngan_chan: Mapped[str | None] = mapped_column(Text)
    needs_review: Mapped[bool] = mapped_column(server_default=text("true"))
    review_status: Mapped[str] = mapped_column(Text, server_default="pending_review")
    source_locator: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MappingRun(Record):
    __tablename__ = "mapping_runs"

    batch_id: Mapped[UUID] = mapped_column(ForeignKey("upload_batches.id"))
    model_name: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    mapping_result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    status: Mapped[str] = mapped_column(Text, server_default="pending")


class ReviewEvent(Record):
    __tablename__ = "review_events"

    issue_id: Mapped[UUID] = mapped_column(ForeignKey("issues.id"))
    actor: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    changes: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class CostEvent(Record):
    __tablename__ = "cost_events"

    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("upload_batches.id", ondelete="SET NULL"))
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    task_type: Mapped[str] = mapped_column(Text)


class AiSuggestion(Record):
    """AI review-assistant output. Derived data, never part of A–T; follows its issue on delete."""
    __tablename__ = "ai_suggestions"

    issue_id: Mapped[UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"))
    input_hash: Mapped[str] = mapped_column(Text)
    model_name: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    requested_by: Mapped[str | None] = mapped_column(Text)


class IssueEnrichment(Record):
    """AI topic metadata for a confirmed issue (Phase 3B). Derived data, never part of A–T or column G."""
    __tablename__ = "issue_enrichments"

    issue_id: Mapped[UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"))
    call_id: Mapped[UUID | None]
    input_hash: Mapped[str] = mapped_column(Text)
    model_name: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    taxonomy_version: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    topic_code: Mapped[str | None] = mapped_column(Text)
    secondary_codes: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    classification: Mapped[str | None] = mapped_column(Text)
    evidence_quote: Mapped[str | None] = mapped_column(Text)
    keywords: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    function_hint: Mapped[str | None] = mapped_column(Text)
    suggested_topic_text: Mapped[str | None] = mapped_column(Text)
    medical_context: Mapped[str | None] = mapped_column(Text)
    medical_evidence: Mapped[str | None] = mapped_column(Text)
    medical_source: Mapped[str | None] = mapped_column(Text)
    activity_stage: Mapped[str | None] = mapped_column(Text)
    activity_evidence: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    requested_by: Mapped[str | None] = mapped_column(Text)
