"""Derive the real processing state of an uploaded PDF from the database.

Nothing here invents a percentage: the stage is "parsing" until the extraction agent records
its plan, and chunk counts come from mapping_runs rows written as chunks finish.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models import Issue, MappingRun, UploadBatch

PENDING, PROCESSING, COMPLETED, FAILED, READY = "pending", "processing", "completed", "failed", "ready"

FAILURE_MESSAGES = {
    "no_issues": "AI không tìm thấy dòng bất cập nào có thể bàn giao trong tài liệu.",
    "interrupted": "Lượt xử lý bị gián đoạn (ứng dụng khởi động lại). Hãy thử xử lý lại.",
    "unexpected_error": "Lượt xử lý gặp lỗi không dự kiến. Hãy thử xử lý lại.",
    "PdfParseError": "Không đọc được PDF (hỏng hoặc cần mật khẩu).",
    "batch_unavailable": "Tài liệu không còn ở trạng thái có thể xử lý.",
}


PROVIDER_MESSAGES = {
    "http_401": "Không xác thực được với nhà cung cấp AI. Kiểm tra OPENROUTER_API_KEY.",
    "http_402": "Tài khoản nhà cung cấp AI hết hạn mức thanh toán.",
    "http_403": "Nhà cung cấp AI từ chối yêu cầu (quyền truy cập hoặc model).",
    "http_404": "Model AI không tồn tại. Kiểm tra MODEL_ID.",
    "http_429": "Nhà cung cấp AI đang giới hạn tốc độ. Hãy thử lại sau ít phút.",
    "timeout": "Nhà cung cấp AI không phản hồi kịp thời gian chờ. Có thể tăng OPENROUTER_TIMEOUT_SECONDS (khuyến nghị 120 cho bảng dài).",
    "network": "Không kết nối được tới nhà cung cấp AI.",
    "provider_json": "Phản hồi của nhà cung cấp AI không hợp lệ.",
}


def failure_message(code: str | None) -> str:
    """User-facing reason for a stored failure code; unknown codes stay generic, never raw."""
    if code in FAILURE_MESSAGES:
        return FAILURE_MESSAGES[code]
    if code in PROVIDER_MESSAGES:
        return PROVIDER_MESSAGES[code]
    if code and code.startswith("http_5"):
        return "Nhà cung cấp AI đang lỗi tạm thời. Hãy thử lại sau."
    if code:
        return "AI trả kết quả không đạt kiểm tra dữ liệu ở một số nhóm dòng. Hãy thử xử lý lại."
    return "Lượt xử lý chưa hoàn tất."


@dataclass(frozen=True)
class BatchProgress:
    status: str                # upload_batches.status, or "processing" while a worker owns it
    stage: str                 # pending | parsing | extracting | done | failed
    chunks_total: int | None
    chunks_done: int
    chunks_failed: int
    page_count: int | None
    issues: int
    waiting: int               # issues still pending_review
    failure: str | None        # first known failure code


@dataclass(frozen=True)
class WorkflowStep:
    key: str
    label: str
    state: str                 # pending | processing | completed | failed | ready
    detail: str


def batch_progress(session: Session, batch_id: UUID, running: bool = False) -> BatchProgress | None:
    batch = session.get(UploadBatch, batch_id)
    if batch is None:
        return None
    status = PROCESSING if running and batch.status in {PENDING, FAILED, PROCESSING} else batch.status
    runs = session.execute(select(MappingRun.status, MappingRun.mapping_result)
                           .where(MappingRun.batch_id == batch_id)
                           .order_by(MappingRun.created_at, MappingRun.id)).all()
    plan = next((result for _, result in reversed(runs)
                 if result and result.get("diagnostic") == "progress_plan"), None)
    chunks = [(run_status, result or {}) for run_status, result in runs
              if "chunk_index" in (result or {})]
    failure = next((result.get("diagnostic") or result.get("error_code")
                    for run_status, result in runs
                    if run_status == "failed" and result
                    and (result.get("diagnostic") in FAILURE_MESSAGES or result.get("error_code"))), None)
    issues = session.scalar(select(func.count()).select_from(Issue).where(Issue.batch_id == batch_id)) or 0
    waiting = session.scalar(select(func.count()).select_from(Issue).where(
        Issue.batch_id == batch_id, Issue.review_status == "pending_review")) or 0
    if status == PROCESSING:
        stage = "extracting" if plan else "parsing"
    elif status == COMPLETED:
        stage = "done"
    elif status == FAILED:
        stage = "failed"
    else:
        stage = "pending"
    return BatchProgress(
        status=status, stage=stage,
        chunks_total=plan.get("chunks_total") if plan else None,
        chunks_done=sum(1 for run_status, _ in chunks if run_status == "completed"),
        chunks_failed=sum(1 for run_status, _ in chunks if run_status == "failed"),
        page_count=plan.get("page_count") if plan else None,
        issues=issues, waiting=waiting, failure=failure,
    )


def display_status(progress: BatchProgress) -> tuple[str, str]:
    """Label and tone for the status badge: Chờ xử lý / Đang xử lý / Chờ duyệt / Hoàn thành / Thất bại."""
    if progress.status == COMPLETED:
        return (("Chờ duyệt", "pending_review") if progress.waiting else ("Hoàn thành", "confirmed"))
    return {PENDING: ("Chờ xử lý", "pending"), PROCESSING: ("Đang xử lý", "processing"),
            FAILED: ("Thất bại", "rejected")}.get(progress.status, (progress.status, "pending"))


def workflow_steps(progress: BatchProgress | None) -> list[WorkflowStep]:
    """The three tracker steps, each driven only by stored state."""
    if progress is None:
        return [WorkflowStep("upload", "Thêm tài liệu", PENDING, "Chưa có tài liệu"),
                WorkflowStep("ai", "AI xử lý", PENDING, "Chờ tài liệu"),
                WorkflowStep("review", "Duyệt dữ liệu", PENDING, "Chưa có dữ liệu để duyệt")]
    if progress.status == PROCESSING:
        if progress.stage == "parsing":
            detail = "Đang đọc PDF và nhận dạng chữ"
        else:
            total = progress.chunks_total or 0
            detail = f"Gemini và kiểm tra: {progress.chunks_done}/{total} nhóm dòng"
        ai = WorkflowStep("ai", "AI xử lý", PROCESSING, detail)
    elif progress.status == COMPLETED:
        ai = WorkflowStep("ai", "AI xử lý", COMPLETED, f"Đã tạo {progress.issues} lỗi")
    elif progress.status == FAILED:
        ai = WorkflowStep("ai", "AI xử lý", FAILED, failure_message(progress.failure))
    else:
        ai = WorkflowStep("ai", "AI xử lý", PENDING, "Sẵn sàng xử lý")
    upload = WorkflowStep("upload", "Thêm tài liệu", COMPLETED, "Đã tải lên")
    if progress.status == COMPLETED and progress.issues:
        if progress.waiting:
            review = WorkflowStep("review", "Duyệt dữ liệu", READY, f"{progress.waiting} lỗi chờ duyệt")
        else:
            review = WorkflowStep("review", "Duyệt dữ liệu", COMPLETED, "Đã duyệt hết")
    elif progress.issues and progress.status == FAILED:
        review = WorkflowStep("review", "Duyệt dữ liệu", PENDING, "Cần xử lý lại trước khi duyệt")
    else:
        review = WorkflowStep("review", "Duyệt dữ liệu", PENDING, "Chưa có dữ liệu để duyệt")
    return [upload, ai, review]
