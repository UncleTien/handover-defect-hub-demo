from datetime import date
from html import escape
from math import ceil

import streamlit as st
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.ghost_input import ghost_input
from app.pdf_viewer import pdf_unavailable_reason, render_pdf_viewer
from app.quality_panel import render_quality
from app.ui import PAGE_UPLOAD, REVIEW_STATUS, context
from models import ReviewEvent, UploadBatch
from repositories.issue_repository import review_counts, review_page
from services.export_headers import EXPORT_HEADERS
from services.batch_progress import batch_progress, failure_message
from services.inline_ai import stored_candidates
from services.inline_suggest import analyse, parse_date
from services.issue_fields import MAX_REJECT_REASON
from services.issue_fields import (NOT_OVERDUE, OVERDUE, OVERDUE_KEY, OVERDUE_LABEL, UNDETERMINED, normalize_value, overdue_basis,
                                   overdue_state, rule_overdue)
from services.issue_review_service import MAX_OVERRIDE_REASON, review_issues, stt_problem
from services.quality_service import assess_review_issue
from services.issue_fields import ISSUE_FIELDS
from services.report_service import REPORT_FIELDS, reject_reason


LABELS = dict(zip(REPORT_FIELDS, EXPORT_HEADERS))
GROUPS = {
    "Nội dung": "ABCDE",
    "Phân loại và cảnh báo": "FGIJ",
    "Xử lý và chi phí": "HKLMNOP",
    "Đánh giá và phòng ngừa": "QRST",
}
PAGE_SIZE = 8


def render_review_header(batch, project, confirmed, total) -> None:
    percent = round(confirmed / total * 100) if total else 0
    state_label, tone = ("Đang duyệt", "active") if batch.status == "completed" else ("Chưa hoàn tất", "warn")
    st.html(
        '<div class="handover-review-head">'
        '<div class="handover-rh-title"><h1>Duyệt dữ liệu</h1>'
        '<p>Kiểm tra, đối chiếu với PDF gốc và chỉnh sửa thông tin nếu cần.</p></div>'
        f'<span class="handover-rh-pill handover-rh-{tone}">● {state_label}</span>'
        f'<div class="handover-rh-file"><strong>{escape(project or "Chưa rõ dự án")}</strong>'
        f'<span>{escape(batch.original_filename)}</span></div>'
        f'<div class="handover-rh-progress"><strong>{total} lỗi</strong>'
        f'<div class="handover-rh-bar"><i style="width:{percent}%"></i></div>'
        f'<span>{confirmed} / {total} đã xác nhận ({percent}%)</span></div></div>'
    )


def render_empty_review(sessions, batch_id, status, search) -> None:
    """Explain why nothing can be reviewed instead of showing a bare empty list."""
    progress = None
    if batch_id:
        try:
            with sessions() as session:
                progress = batch_progress(session, batch_id)
        except SQLAlchemyError:
            st.warning("Không đọc được trạng thái tài liệu.")
    if progress and progress.status in {"pending", "processing"}:
        st.info("Tài liệu này chưa được AI xử lý xong nên chưa có lỗi để duyệt. "
                "Theo dõi tiến độ ở trang Tải PDF.")
    elif progress and progress.status == "failed":
        st.warning(failure_message(progress.failure) + " Hãy xử lý lại ở trang Tải PDF.")
    elif progress and progress.issues and not progress.waiting and status == "pending_review":
        st.success("Tài liệu này không còn lỗi chờ duyệt. Đổi bộ lọc trạng thái để xem lỗi đã xử lý.")
    elif search:
        st.info("Không có lỗi khớp từ khóa tìm kiếm. Hãy đổi từ khóa hoặc bộ lọc.")
    else:
        st.info("Không có lỗi khớp bộ lọc. Hãy đổi trạng thái hoặc chọn tài liệu khác.")
    st.page_link(PAGE_UPLOAD, label="Mở trang Tải PDF", icon=":material/upload_file:")


def reset_queue() -> None:
    st.session_state.review_page_index = 0
    st.session_state.pop("review_selected", None)
    st.session_state.pop("review_select_last", None)
    st.session_state.review_checked = set()
    st.session_state.pop("review_attestation", None)


def remember_field(issue_id, field, key, original) -> None:
    drafts = st.session_state.review_drafts
    draft = drafts.setdefault(issue_id, {})
    value = st.session_state[key]
    if value == original:
        draft.pop(field, None)
    else:
        draft[field] = value
    if not draft:
        drafts.pop(issue_id)


WIDE_FIELDS = "EHNOT"


def store_ghost(issue_id, field, letter, component_key, key) -> None:
    """Move what the ghost field returned (accepted suggestion or typed text) into the review draft; nothing is saved yet."""
    payload = st.session_state.get(component_key) or {}
    text = str(payload.get("value", "")).strip()
    if letter == "K":
        value = parse_date(text) if text else None
        if text and value is None:
            st.session_state.review_error = "Hạn xử lý (K) cần có dạng ngày/tháng/năm, ví dụ 17/09/2024."
            return
    else:
        value = text
    st.session_state[key] = value
    remember_field(issue_id, field, key, None if letter == "K" else "")


def render_ghost_field(issue, field, letter, label, draft, suggestion) -> None:
    """An empty field that has evidence in the extracted text: pale suggestion, Tab to accept, typing replaces it."""
    key = f"review-field-{issue.id}-{field}"
    component_key = f"ghost-{issue.id}-{field}"
    current = draft.get(field)
    shown = f"{current:%d/%m/%Y}" if letter == "K" and current else str(current or "")
    # Arguments that change make Streamlit rebuild the component (and drop the BU's focus), so the starting text is frozen
    # per issue; the component keeps its own text afterwards and only "Bỏ chỉnh sửa" or another issue resets it.
    shown = st.session_state.ghost_init.setdefault(field, shown)
    ghost_input(label, value=shown, suggestion=suggestion.text, kind=suggestion.kind,
                accept_enabled=suggestion.accept_enabled, key=component_key,
                multiline=letter in WIDE_FIELDS, placeholder="dd/mm/yyyy" if letter == "K" else "",
                on_change=lambda: store_ghost(issue.id, field, letter, component_key, key))

OVERDUE_CHOICES = {"rule": "Giữ theo quy tắc", "yes": "BU xác định: có quá hạn", "no": "BU xác định: không quá hạn"}


def note(text: str = "", tone: str = "info") -> None:
    """A one-line note under a field. Always rendered (empty when there is nothing to say) so the form keeps the same element
    structure and the suggestion fields below it are not rebuilt while the BU types."""
    st.html(f'<div class="handover-field-note handover-field-note-{tone}">{escape(text)}</div>')


def remember_stt(issue_id, key, original) -> None:
    drafts = st.session_state.review_drafts
    value = str(st.session_state[key]).strip()
    st.session_state[key] = value
    draft = drafts.setdefault(issue_id, {})
    if value == original:
        draft.pop("stt", None)
    else:
        draft["stt"] = value
    if not draft:
        drafts.pop(issue_id)


def remember_override(issue_id, choice_key, reason_key) -> None:
    drafts = st.session_state.review_drafts
    draft = drafts.setdefault(issue_id, {})
    choice = st.session_state[choice_key]
    if choice == "rule":
        draft.pop("overdue_override", None)
    else:
        draft["overdue_override"] = {"value": choice == "yes", "reason": str(st.session_state.get(reason_key, "")).strip()}
    if not draft:
        drafts.pop(issue_id)


def draft_kn(issue, draft):
    """K and N as the form currently holds them (the rule must be evaluated on what the BU will confirm, not on the stored text)."""
    deadline = draft["han_xu_ly"] if "han_xu_ly" in draft else issue.han_xu_ly
    result = draft["ket_qua_xu_ly"] if "ket_qua_xu_ly" in draft else issue.ket_qua_xu_ly
    return deadline, ((result or "").strip() or None) if isinstance(result, str) or result is None else result


def draft_problems(issue, draft) -> dict[str, str]:
    """Things that stop the BU from confirming this issue as edited; each names the field. Checked again by `review_issues`."""
    problems = {}
    if "stt" in draft:
        try:
            value = normalize_value("stt", str(draft["stt"]).strip())
        except ValueError:
            problems["stt"] = "STT phải là số nguyên dương, chỉ gồm chữ số."
        else:
            try:
                with sessions() as session:
                    if message := stt_problem(session, issue, value):
                        problems["stt"] = message
            except SQLAlchemyError:
                problems["stt"] = "Chưa kiểm tra được STT trùng. Hãy thử lại."
    override = draft.get("overdue_override")
    if override and not override.get("reason"):
        deadline, result = draft_kn(issue, draft)
        if override["value"] != rule_overdue(deadline, result, date.today()):
            problems["canh_bao_qua_han"] = "Cần ghi lý do điều chỉnh cảnh báo quá hạn (L)."
    return problems


def render_stt(issue, draft, label, problems) -> None:
    key = f"review-field-{issue.id}-stt"
    original = "" if issue.stt is None else str(issue.stt)
    if key not in st.session_state:
        st.session_state[key] = str(draft.get("stt", original))
    st.text_input(label, key=key, max_chars=5, on_change=remember_stt, args=(issue.id, key, original),
                  help="Số thứ tự của dòng trong tài liệu, không phải mã định danh. Chỉ sửa khi hệ thống đọc sai; "
                       "không được trùng STT của dòng khác trong cùng tài liệu.")
    note(problems.get("stt") or (f"Hệ thống đọc là {original}." if "stt" in draft and original else ""),
         "error" if "stt" in problems else "info")


def render_project(issue, draft, label, projects, batch) -> None:
    key = f"review-field-{issue.id}-project_id"
    if key not in st.session_state:
        st.session_state[key] = draft.get("project_id", issue.project_id)
    st.selectbox(label, list(projects), key=key, format_func=lambda pid: projects.get(pid, "Dự án không còn trong danh mục"),
                 on_change=remember_field, args=(issue.id, "project_id", key, issue.project_id),
                 help="Mặc định là dự án đã chọn khi tải PDF. Chỉ chọn trong danh mục dự án; đổi ở đây chỉ áp dụng cho lỗi này.")
    chosen = st.session_state[key]
    upload_project = projects.get(batch.project_id) if batch.project_id else None
    note(f"Khác dự án chọn khi tải PDF ({upload_project}). Chỉ lỗi này được đổi; các lỗi khác của tài liệu giữ nguyên."
         if upload_project and chosen != batch.project_id else "", "warn")


def render_overdue(issue, draft, label, problems) -> None:
    today = date.today()
    deadline, result = draft_kn(issue, draft)
    state_now = overdue_state(deadline, result, today)
    system = rule_overdue(deadline, result, today)
    st.caption(label)
    chip = {OVERDUE: "overdue", NOT_OVERDUE: "confirmed", UNDETERMINED: "pending_review"}[state_now]
    st.html(f'<span class="handover-status handover-status-{chip}">{OVERDUE_LABEL[state_now]}</span>'
            f'<div class="handover-field-note handover-field-note-info">{escape(overdue_basis(deadline, result, today))}</div>')
    choice_key = f"review-field-{issue.id}-overdue_override"
    reason_key = f"{choice_key}_reason"
    stored = draft.get("overdue_override")
    if choice_key not in st.session_state:
        st.session_state[choice_key] = "rule" if not stored else ("yes" if stored["value"] else "no")
        st.session_state[reason_key] = (stored or {}).get("reason", "")
    labels = {**OVERDUE_CHOICES, ("yes" if system else "no"): OVERDUE_CHOICES["yes" if system else "no"] + " (trùng quy tắc)"}
    adjustable = deadline is not None
    choice = st.selectbox("Điều chỉnh của BU", list(OVERDUE_CHOICES), key=choice_key, format_func=labels.get,
                          disabled=not adjustable, label_visibility="collapsed",
                          on_change=remember_override, args=(issue.id, choice_key, reason_key),
                          help="L do hệ thống tính từ K và N, không dùng AI. BU chỉ điều chỉnh khi có căn cứ; giá trị hệ thống, "
                               "giá trị BU, lý do, người sửa và thời điểm được lưu lại.")
    st.text_input("Lý do điều chỉnh L", key=reason_key, max_chars=MAX_OVERRIDE_REASON, disabled=choice == "rule" or not adjustable,
                  label_visibility="collapsed", placeholder="Lý do điều chỉnh (bắt buộc khi điều chỉnh)",
                  on_change=remember_override, args=(issue.id, choice_key, reason_key))
    redundant = choice != "rule" and (choice == "yes") == system
    note(problems.get("canh_bao_qua_han")
         or ("Trùng với kết quả theo quy tắc nên sẽ không được lưu như một điều chỉnh." if redundant else "")
         or ("Cần có hạn xử lý (K) mới xét và điều chỉnh được cảnh báo này." if not adjustable else ""),
         "error" if "canh_bao_qua_han" in problems else "warn")


def render_overdue_history(changes, value) -> None:
    entry = (changes or {}).get(OVERDUE_KEY)
    st.caption(f"Cảnh báo quá hạn: {'Có' if value else 'Không'}" + (" · BU đã điều chỉnh" if entry else ""))
    if entry:
        st.text(f"Quy tắc cho: {'có' if entry['system'] else 'không'} quá hạn · BU đặt: {'có' if entry['override'] else 'không'}\n"
                f"Lý do: {entry['reason']}")


def render_fields(issue, overdue, event, draft, flagged=frozenset(), suggestions=None, statuses=None,
                  authoritative_project=None, projects=None, batch=None, problems=None) -> None:
    """Render A–T by group; short fields share a row, long text fields use full width."""
    changes = (event.changes or {}) if event else {}
    for group, letters in GROUPS.items():
        st.html(f'<div class="handover-form-group">{escape(group)}</div>')
        pair, slot = None, 0
        for letter in letters:
            if letter in WIDE_FIELDS:
                pair, host = None, st.container()
            else:
                if pair is None or slot == 2:
                    pair, slot = st.columns(2), 0
                host, slot = pair[slot], slot + 1
            with host:
                render_field(issue, overdue, changes, draft, letter, letter in flagged, suggestions or {}, statuses or {},
                             authoritative_project, projects, batch, problems or {})


def render_field(issue, overdue, changes, draft, letter, flagged=False, suggestions=None, statuses=None,
                 authoritative_project=None, projects=None, batch=None, problems=None) -> None:
    field = REPORT_FIELDS[ord(letter) - ord("A")]
    # ⚠ marks a column named by a data-quality finding (see the panel above the form).
    label = f"{letter}. {LABELS[field]}" + (" *" if letter == "E" else "") + (" ⚠" if flagged else "")
    value = overdue if letter == "L" else authoritative_project if letter == "B" else getattr(issue, field)
    if issue.review_status == "pending_review" and letter in "ABL" and projects is not None and batch is not None:
        {"A": lambda: render_stt(issue, draft, label, problems or {}),
         "B": lambda: render_project(issue, draft, label, projects, batch),
         "L": lambda: render_overdue(issue, draft, label, problems or {})}[letter]()
        return
    if letter == "L":
        render_overdue_history(changes, value)
        return
    if letter == "B" and "project_id" in changes:
        st.caption(label)
        st.text(f"{value}\nBU đã đổi từ: {changes['project_id'].get('old_name') or 'dự án trước'}")
        return
    if letter in "AB" or issue.review_status != "pending_review":
        st.caption(label)
        st.text(("Có" if value else "Không") if isinstance(value, bool)
                else str(value) if value is not None else "Chưa có thông tin")
        if field in changes:
            st.caption("Giá trị AI trước khi BU sửa")
            st.text(changes[field]["old"] or "Chưa có thông tin")
        return
    if field in (suggestions or {}):
        render_ghost_field(issue, field, letter, label, draft, suggestions[field])
        return
    if field in (statuses or {}):
        render_ghost_field(issue, field, letter, label, draft, statuses[field])
        return
    key = f"review-field-{issue.id}-{field}"
    if letter not in "CKIJ":
        value = str(value) if value is not None else ""
    if key not in st.session_state:
        st.session_state[key] = draft.get(field, value)
    kwargs = dict(key=key, on_change=remember_field, args=(issue.id, field, key, value))
    if letter in "CK":
        st.date_input(label, value=None, min_value=date(1900, 1, 1),
                      max_value=date(2100, 12, 31), **kwargs)
    elif letter in "IJ":
        st.selectbox(label, [None, False, True],
                     format_func={None: "Chưa có thông tin", False: "Không", True: "Có"}.get,
                     **kwargs)
    elif letter in WIDE_FIELDS:
        st.text_area(label, **kwargs)
    else:
        st.text_input(label, **kwargs)


header_slot = st.container(key="review_header")
sessions, settings, projects = context()
state = st.session_state
drafts = state.setdefault("review_drafts", {})
state.setdefault("review_checked", set())
if message := state.pop("review_message", None):
    st.success(message)
if error := state.pop("review_error", None):
    st.error(error)

try:
    with sessions() as session:
        batches = {batch.id: batch for batch in session.scalars(
            select(UploadBatch).order_by(UploadBatch.created_at.desc())
        )}
        if (linked := state.pop("review_open_batch", None)) in batches:
            state.review_batch = linked
            state.review_status = state.pop("review_open_status", "pending_review")
            state.review_search = state.pop("review_open_search", "")
            state.active_batch = linked
            reset_queue()
        elif "review_batch" not in state and state.get("active_batch") in batches:
            # Widget keys vanish when another page runs; active_batch keeps the chosen document.
            state.review_batch = state.active_batch
        if "review_status" not in state and state.get("active_review_status") in REVIEW_STATUS:
            state.review_status = state.active_review_status
        filters = st.container(key="review_filters")
        file_filter, status_filter = filters.columns([2.4, 1.2])
        batch_id = file_filter.selectbox(
            "Tài liệu", [None, *batches], key="review_batch", on_change=reset_queue,
            format_func=lambda value: (
                f"{batches[value].original_filename} · {str(value)[:8]}" if value else "Tất cả tài liệu"
            ),
        )
        status = status_filter.selectbox(
            "Trạng thái duyệt", list(REVIEW_STATUS), key="review_status",
            format_func=REVIEW_STATUS.__getitem__, on_change=reset_queue,
        )
        state.active_review_status = status
        search = state.get("review_search", "")
        counts = review_counts(session, batch_id)
        page = state.get("review_page_index", 0)
        rows, total = review_page(session, status, batch_id, page, PAGE_SIZE, search=search)
        if page and page >= max(1, ceil(total / PAGE_SIZE)):
            state.review_page_index = max(0, ceil(total / PAGE_SIZE) - 1)
            state.pop("review_selected", None)
            st.rerun()
except SQLAlchemyError:
    st.error("Không tải được danh sách lỗi. Hãy tải lại trang để thử lại.")
    st.stop()

review_total = sum(counts.values())
confirmed = counts.get("confirmed", 0)
# Always rendered (empty when there is no draft): a caption that appears and disappears would shift every element below it,
# and Streamlit would rebuild the PDF viewer and the suggestion fields (dropping focus) on the first edit.
with st.container(key="review_draft_note"):
    if drafts:
        st.caption(f"{len(drafts)} bản nháp trong phiên. Các thay đổi vào kho khi bạn xác nhận.")
if not rows:
    render_empty_review(sessions, batch_id, status, search)
    st.stop()

issue_by_id = {issue.id: (issue, overdue) for issue, overdue in rows}
ids = list(issue_by_id)
if state.get("review_selected") not in issue_by_id:
    state.review_selected = ids[-1] if state.pop("review_select_last", False) else ids[0]
selected = state.review_selected
issue, overdue = issue_by_id[selected]
checked = state.review_checked
with header_slot:
    render_review_header(batches[issue.batch_id], projects.get(issue.project_id),
                         confirmed, review_total)


def move_issue_page(index, last=False) -> None:
    state.review_page_index = max(0, index)
    state.review_select_last = last
    state.pop("review_selected", None)


def toggle_issue(issue_id, key) -> None:
    if state[key]:
        checked.add(issue_id)
    else:
        checked.discard(issue_id)
    state.pop("review_attestation", None)


state.setdefault("review_actor_widget", state.get("review_actor", ""))
actor = state.review_actor_widget


def apply(issue_ids, action, edits=None, reason=None) -> None:
    try:
        review_issues(sessions, issue_ids, actor, action, edits, reason)
    except ValueError as exc:
        state.review_error = str(exc)
    except SQLAlchemyError:
        state.review_error = "Không lưu được kết quả duyệt. Hãy thử lại."
    else:
        for issue_id in issue_ids:
            drafts.pop(issue_id, None)
        checked.difference_update(issue_ids)
        state.pop("review_attestation", None)
        state.review_message = (
            f"Đã xác nhận {len(issue_ids)} lỗi." if action == "confirmed" else "Đã từ chối lỗi."
        )


with st.container(key="review_workspace"):
    source_slot, detail = st.columns([1.22, 1], gap="medium")

with detail.container(border=True, key="review_detail"):
    selected_index = ids.index(selected)
    def move_issue(offset):
        index = selected_index + offset
        if 0 <= index < len(ids):
            state.review_selected = ids[index]
        else:
            move_issue_page(page + offset, last=offset < 0)

    # Streamlit 1.41 has no horizontal container; CSS lays this block out as a row.
    list_col = st.container(key="review_head")
    list_col.html('<div class="handover-detail-title">Kiểm tra &amp; chỉnh sửa</div>')
    with list_col.popover("Danh sách lỗi", icon=":material/tune:"):
        st.caption(f"{total} lỗi khớp bộ lọc")
        before, position, after = st.columns([1, 1.4, 1], vertical_alignment="center")
        before.button(":material/chevron_left:", key="review_prev", help="Trang trước danh sách lỗi",
                      disabled=page == 0, on_click=move_issue_page, args=(page - 1,))
        position.caption(f"Trang {page + 1} / {ceil(total / PAGE_SIZE)}")
        after.button(":material/chevron_right:", key="review_next", help="Trang sau danh sách lỗi",
                     disabled=(page + 1) * PAGE_SIZE >= total,
                     on_click=move_issue_page, args=(page + 1,))
        with st.container(height=370, border=False, key="review_issue_list"):
            for item, _ in rows:
                key = f"review-tick-{item.id}"
                tick, item_button = st.columns([.35, 2.65], vertical_alignment="center")
                label = f"{item.stt if item.stt is not None else '—'} · {item.mo_ta_van_de}"
                if item.review_status == "pending_review" and batches[item.batch_id].status == "completed":
                    state[key] = item.id in checked
                    tick.checkbox(f"Tick {label[:75]}", key=key, label_visibility="collapsed",
                                  on_change=toggle_issue, args=(item.id, key))
                item_button.button(label[:64] + ("…" if len(label) > 64 else ""),
                                   help=label, key=f"review-item-{item.id}", use_container_width=True,
                                   type="primary" if item.id == selected else "secondary",
                                   on_click=lambda item_id=item.id: state.update(review_selected=item_id))
                source_page = (item.source_locator or {}).get("page")
                notes = [REVIEW_STATUS[item.review_status]]
                if source_page:
                    notes.append(f"Trang {source_page}")
                if item.id in drafts:
                    notes.append("Có bản nháp")
                item_button.caption(" · ".join(notes))


    previous_issue, current_issue, next_issue, search_col = st.columns(
        [.42, 1.2, .42, 2.2], vertical_alignment="center")
    previous_issue.button(":material/chevron_left:", key="review_issue_prev", help="Lỗi trước",
                          disabled=page == 0 and selected_index == 0,
                          on_click=move_issue, args=(-1,), use_container_width=True)
    current_issue.html(
        f"<div class='handover-review-position'><strong>STT {issue.stt if issue.stt is not None else '—'}</strong>"
        f"<span>{page * PAGE_SIZE + selected_index + 1} / {total}</span></div>"
    )
    next_issue.button(":material/chevron_right:", key="review_issue_next", help="Lỗi sau",
                      disabled=page * PAGE_SIZE + selected_index + 1 >= total,
                      on_click=move_issue, args=(1,), use_container_width=True)
    search_col.text_input(
        "Tìm lỗi", key="review_search", on_change=reset_queue, label_visibility="collapsed",
        placeholder="Tìm STT, nội dung lỗi…",
        help="Có thể tìm STT báo cáo, STT nguồn và tiếng Việt không dấu.",
    )

    source_page = (issue.source_locator or {}).get("page")
    issue_type = issue.phan_loai_hang_muc or issue.phan_loai_mang_viec or "Chưa phân loại"
    event = None
    batch_complete = batches[issue.batch_id].status == "completed"
    with st.container(key="review_scroll", height=520, border=False):
        st.html(
            '<div class="handover-review-source">'
            f'<span>◎ Trang nguồn: {escape(str(source_page)) if source_page else "Chưa rõ"}</span>'
            f'<span class="handover-chip">Loại: {escape(str(issue_type))}</span></div>'
        )
        # One compact row: review status plus, when the business rule says so, the overdue chip.
        st.html(
            f'<span class="handover-status handover-status-{issue.review_status}">{REVIEW_STATUS[issue.review_status]}</span>'
            + ('<span class="handover-status handover-status-overdue" title="Hạn xử lý đã qua và chưa có kết quả xử lý">'
               'Quá hạn xử lý</span>' if overdue else "")
        )
        if not batch_complete:
            st.warning("Lượt tải xử lý chưa hoàn tất. Các dòng còn lại chỉ dùng để đối chiếu.")
        if issue.review_status != "pending_review":
            try:
                with sessions() as session:
                    event = session.scalar(select(ReviewEvent).where(
                        ReviewEvent.issue_id == selected
                    ).order_by(ReviewEvent.created_at.desc(), ReviewEvent.id.desc()).limit(1))
            except SQLAlchemyError:
                st.warning("Tạm thời không tải được lịch sử duyệt.")
            if event:
                edited = any(key in ISSUE_FIELDS for key in (event.changes or {}))
                source_label = "BU đã chỉnh sửa và xác nhận" if edited else REVIEW_STATUS[issue.review_status]
                st.caption(f"{source_label} · {event.actor} · {event.created_at:%d/%m/%Y %H:%M}")
                if issue.review_status == "rejected":
                    st.caption("Lý do từ chối: " + (reject_reason(event.changes) or "chưa ghi lý do"))
        with st.container(border=True, key="review_extracted_issue"):
            st.html('<div class="handover-extracted-label"><strong>Nội dung lỗi</strong> (trích xuất)</div>')
            st.write(issue.mo_ta_van_de)
        quality = None
        try:
            with sessions() as session:
                quality = assess_review_issue(
                    session, issue, project_name=projects.raw.get(issue.project_id),
                    pdf_available=pdf_unavailable_reason(settings.upload_dir, batches[issue.batch_id].storage_path)[1] is None)
        except SQLAlchemyError:
            st.caption("Tạm thời không tính được kiểm tra chất lượng dữ liệu.")
        else:
            render_quality(quality)
        draft = drafts.get(selected, {})
        problems = draft_problems(issue, draft) if issue.review_status == "pending_review" and draft else {}
        analysis = None
        if issue.review_status == "pending_review":
            try:
                with sessions() as session:
                    analysis = analyse(issue, stored_candidates(session, issue, settings.model_id))
            except SQLAlchemyError:
                analysis = analyse(issue)
        suggestions = analysis.suggestions if analysis else {}
        if state.get("ghost_issue") != selected:
            state.ghost_init, state.ghost_issue = {}, selected
        with st.expander("Thông tin chi tiết (A – T)", expanded=True):
            render_fields(issue, overdue, event, draft,
                          {letter for finding in quality.findings for letter in finding.fields} if quality else frozenset(),
                          suggestions, analysis.statuses if analysis else {}, projects.get(issue.project_id),
                          projects, batches[issue.batch_id], problems)
        if draft and issue.review_status == "pending_review" and st.button("Bỏ chỉnh sửa"):
            drafts.pop(selected)
            for field in draft:
                state.pop(f"review-field-{selected}-{field}", None)
            state.pop(f"review-field-{selected}-overdue_override_reason", None)
            state.ghost_init = {}
            st.rerun()
        if checked:
            st.caption(f"Đã tick {len(checked)} lỗi trên các trang.")
            st.button("Bỏ chọn tất cả", on_click=lambda: (
                checked.clear(), state.pop("review_attestation", None)))
            if any(issue_id in drafts for issue_id in checked):
                st.info("Lưu và xác nhận riêng các lỗi đã chỉnh sửa trước khi xác nhận theo lô.")
            else:
                attested = st.checkbox("Tôi đã đối chiếu các lỗi đã tick", key="review_attestation")
                st.button(f"Xác nhận {len(checked)} lỗi đã tick", type="primary",
                          disabled=not (attested and actor.strip()), use_container_width=True,
                          on_click=apply, args=(sorted(checked), "confirmed"))

    if issue.review_status == "pending_review":
        with st.container(key="review_actions"):
            state.setdefault("review_actor_widget", state.get("review_actor", ""))
            reason_key = f"review_reject_reason_{selected}"
            actor_col, reason_col = st.columns([.9, 1.35], gap="small")
            actor = actor_col.text_input("Tên người duyệt", key="review_actor_widget",
                                         placeholder="Tên người duyệt (bắt buộc)",
                                         label_visibility="collapsed",
                                         on_change=lambda: state.update(review_actor=state.review_actor_widget))
            reason = reason_col.text_input("Lý do từ chối", key=reason_key, max_chars=MAX_REJECT_REASON,
                                           placeholder="Lý do từ chối (chỉ khi từ chối)",
                                           label_visibility="collapsed")
            reject, save_draft, approve = st.columns([1, 1.1, 1.5])
            reject_label = "Từ chối và bỏ nháp" if draft else "Từ chối"
            reject.button(reject_label, icon=":material/close:", key="review_reject",
                          disabled=not actor.strip() or not batch_complete or not reason.strip(),
                          use_container_width=True,
                          help=None if reason.strip() else "Nhập lý do từ chối ở ô phía trên.",
                          on_click=lambda: apply([selected], "rejected", None, state.get(reason_key)))
            save_draft.button("Lưu thay đổi", icon=":material/save:", key="review_save",
                              disabled=not draft, use_container_width=True,
                              help="Giữ bản nháp trong phiên để tiếp tục đối chiếu.",
                              on_click=lambda: state.update(
                                  review_message="Đã lưu bản nháp trong phiên. Dữ liệu chưa được duyệt."))
            approve.button("Duyệt & tiếp tục", icon=":material/check:", type="primary",
                           key="review_approve", use_container_width=True,
                           disabled=not actor.strip() or not batch_complete or bool(problems),
                           help="Sửa các trường được đánh dấu lỗi trước khi duyệt." if problems else None,
                           on_click=lambda: apply([selected], "confirmed", drafts.get(selected)))

    else:
        # No review controls exist for processed issues in the current workflow: view only.
        with st.container(key="review_readonly"):
            st.caption(f"Chỉ xem · lỗi đang ở trạng thái “{REVIEW_STATUS[issue.review_status]}”.")

with source_slot.container(border=True, key="review_source"):
    render_pdf_viewer(issue, batches[issue.batch_id], settings)
