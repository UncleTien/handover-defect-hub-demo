import streamlit as st
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.ui import (BATCH_STATUS, PAGE_BATCHES, PAGE_REVIEW, batch_worker, context, page_heading,
                    render_status, render_tracker)
from config.settings import ConfigurationError
from models import MappingRun, UploadBatch
from services.batch_progress import batch_progress, display_status, failure_message, workflow_steps
from services.upload_service import UploadError, upload_pdf

POLL_SECONDS = 2


def render_parser_notes(sessions, batch_id) -> None:
    """Show OCR warnings recorded by the parser for a finished or failed batch."""
    try:
        with sessions() as session:
            diagnostics = session.scalars(select(MappingRun.mapping_result).where(
                MappingRun.batch_id == batch_id,
            ).order_by(MappingRun.created_at.desc())).all()
    except SQLAlchemyError:
        st.warning("Không tải được chi tiết cảnh báo xử lý.")
        return
    parser_note = next((item for item in diagnostics if item and
                        item.get("diagnostic") == "parser_review"), None)
    if not parser_note:
        return
    pages = ", ".join(str(item["page"]) for item in parser_note["pages"])
    st.caption(f"Đối chiếu PDF gốc tại các trang có cảnh báo OCR: {pages}.")
    for item in parser_note["pages"]:
        for note in item["notes"]:
            if note["code"] not in {"ocr_check_original", "ocr_cell_check_original"}:
                box = note.get("bbox")
                area = f" · vùng PDF {tuple(round(x) for x in box)}" if box else ""
                st.warning(f"Trang {item['page']}{area}: có nội dung không đọc được.")


def open_review(batch_id) -> None:
    st.session_state.review_open_batch = batch_id
    st.switch_page(PAGE_REVIEW)


def render_batch_panel(sessions, settings, worker, projects, batch_id) -> None:
    """Tracker, status and actions for one batch. Reruns on its own while a worker is active."""
    state = st.session_state
    if worker.recover_interrupted(batch_id):
        st.rerun()
    try:
        with sessions() as session:
            batch = session.get(UploadBatch, batch_id)
            progress = batch_progress(session, batch_id, running=worker.is_running(batch_id))
    except SQLAlchemyError:
        st.error("Không đọc được trạng thái tài liệu. Hãy tải lại trang để thử lại.")
        return
    if batch is None or progress is None:
        st.warning("Tài liệu không còn tồn tại.")
        return
    seen = state.setdefault("upload_seen_status", {})
    if seen.get(batch_id) == "processing" and progress.status != "processing":
        seen[batch_id] = progress.status
        st.rerun()  # app scope: stops polling and refreshes the queue table
    seen[batch_id] = progress.status

    render_tracker(workflow_steps(progress))
    label, tone = display_status(progress)
    st.caption(f"{batch.original_filename} · {projects.get(batch.project_id, 'Chưa rõ dự án')}")
    render_status(label, tone)

    if progress.status == "processing":
        if progress.stage == "parsing" or not progress.chunks_total:
            with st.spinner("Đang đọc PDF, nhận dạng chữ khi cần…"):
                st.caption("Giai đoạn 1/2: Parser/OCR. Chưa có số liệu tiến độ chi tiết.")
        else:
            done = progress.chunks_done + progress.chunks_failed
            st.progress(min(done / progress.chunks_total, 1.0),
                        text=f"Giai đoạn 2/2: Gemini và kiểm tra, {done}/{progress.chunks_total} nhóm dòng "
                             f"({progress.issues} lỗi đã tạo)")
    elif progress.status == "failed":
        st.error(failure_message(progress.failure) + " Bạn có thể thử lại trên tài liệu này.")
        if worker.last_error(batch_id):
            st.caption(f"Mã lỗi kỹ thuật: {worker.last_error(batch_id)}")
        render_parser_notes(sessions, batch_id)
    elif progress.status == "completed":
        render_parser_notes(sessions, batch_id)

    if progress.status in {"pending", "failed"}:
        st.caption("Xử lý gọi Gemini qua OpenRouter và phát sinh chi phí theo từng tài liệu.")
        if st.button("Thử xử lý lại" if progress.status == "failed" else "Xử lý PDF", type="primary",
                     key=f"process-{batch_id}"):
            try:
                settings.require_llm()
            except ConfigurationError as exc:
                st.error(str(exc))
            else:
                worker.submit(batch_id)
                st.rerun()
    if progress.status == "completed" and progress.issues:
        if st.button("Duyệt dữ liệu", type="primary", icon=":material/fact_check:",
                     key=f"review-{batch_id}"):
            open_review(batch_id)
    st.page_link(PAGE_BATCHES, label="Xem tất cả lượt tải", icon=":material/folder_open:")


page_heading("Tải PDF", "Chọn dự án, thêm biên bản và theo dõi đến khi sẵn sàng duyệt.")
sessions, settings, projects = context()
worker = batch_worker()
state = st.session_state
tracker_slot = st.container(key="upload_tracker")
if not projects:
    st.info("Chưa có dự án. Tạo dự án trước khi tải tệp.")
    st.stop()

form_panel = st.container(key="upload_form", border=True)
with form_panel.form("upload", clear_on_submit=False, border=False):
    drop, metadata = st.columns([1.55, 1], gap="medium")
    files = drop.file_uploader("Kéo thả hoặc chọn biên bản PDF", type=["pdf"], accept_multiple_files=True,
                               help=f"Tối đa {settings.max_file_size // (1024 * 1024)} MB mỗi tệp.")
    with metadata:
        project = st.selectbox("Dự án", list(projects), format_func=projects.__getitem__)
        actor = st.text_input("Người tải")
        submitted = st.form_submit_button("Thêm vào hàng chờ", type="primary", use_container_width=True)
if submitted:
    if not files:
        form_panel.warning("Chọn ít nhất một tệp PDF.")
    for file in files:
        try:
            with sessions() as session:
                earlier = session.scalar(select(func.count()).select_from(UploadBatch).where(
                    UploadBatch.project_id == project, UploadBatch.original_filename == file.name,
                    UploadBatch.file_size_bytes == file.size))
            if earlier:
                form_panel.warning(f"{file.name} trùng tên và dung lượng với {earlier} lượt tải trước. "
                                   "Xử lý thêm lần nữa sẽ tạo lỗi trùng và phát sinh chi phí AI.")
        except SQLAlchemyError:
            pass  # The duplicate hint is optional; the upload itself reports real errors.
        try:
            batch = upload_pdf(sessions, settings.upload_dir, settings.max_file_size,
                               project, actor, file.name, file.getvalue())
            state.active_batch = batch.id
            form_panel.success(f"Đã tải {batch.original_filename}. Chọn Xử lý PDF để bắt đầu.")
        except UploadError as exc:
            form_panel.error(str(exc))

queue_column = st.container(border=True, key="upload_queue")
try:
    with sessions() as session:
        available = {b.id: b for b in session.scalars(select(UploadBatch).where(
            UploadBatch.media_type == "application/pdf",
        ).order_by(UploadBatch.created_at.desc()))}
except SQLAlchemyError:
    st.error("Không tải được hàng chờ xử lý. Hãy tải lại trang để thử lại.")
    st.stop()
waiting_batches = [batch for batch in available.values() if batch.status != "completed"]
queue_column.subheader(f"Hàng chờ xử lý ({len(waiting_batches)})")
if waiting_batches:
    queue_column.dataframe([
        {"Tài liệu": batch.original_filename, "Dự án": projects.get(batch.project_id),
         "Trạng thái": BATCH_STATUS.get(batch.status, batch.status), "Ngày tải": batch.created_at}
        for batch in waiting_batches
    ], hide_index=True, use_container_width=True, height=min(250, 36 * (len(waiting_batches) + 1)))
else:
    queue_column.caption("Không có PDF chờ xử lý hoặc cần thử lại.")

if not available:
    with tracker_slot:
        render_tracker(workflow_steps(None))
    st.info("Chưa có tài liệu. Thêm PDF ở trên để bắt đầu.")
    st.stop()

if (linked := state.pop("upload_open_batch", None)) in available:
    state.active_batch = linked
# active_batch is a plain key, so it survives page changes that drop widget keys.
if state.get("active_batch") not in available:
    state.active_batch = next(iter(available))
state.upload_pick = state.active_batch
st.subheader("Trạng thái tài liệu")
st.selectbox("Chọn tài liệu", list(available), key="upload_pick",
             on_change=lambda: state.update(active_batch=state.upload_pick),
             format_func=lambda item: f"{available[item].original_filename} · {str(item)[:8]}")
selected = state.active_batch
if message := state.pop("upload_message", None):
    st.success(message)

active = worker.is_running(selected) or available[selected].status == "processing"
with tracker_slot:
    st.fragment(run_every=POLL_SECONDS if active else None)(render_batch_panel)(
        sessions, settings, worker, projects, selected)
