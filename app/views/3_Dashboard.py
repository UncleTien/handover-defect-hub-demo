from collections import Counter
from datetime import date, timedelta, timezone
from hashlib import sha256
from math import ceil
import re

import pandas as pd
import streamlit as st
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.chart_colors import project_label_colors
from app.report_filters import (ADVANCED_FILTERS, QUICK_FILTERS, STATUS_FILTERS, category_label, category_options,
                                filter_report)
from app.ui import context, page_heading, render_distribution, render_metrics
from services.search_text import display_text
from services.project_alias import display_project_name
from services.report_service import (STATUS_COLUMNS, document_order, export_excel, report_frame, report_rows,
                                      status_cells)


TABLE_SIZE = 50
LOCAL_TZ = timezone(timedelta(hours=7))
STATUS_TONE = {
    "Đã xác nhận": "background-color:#dff3e9;color:#14503a",
    "Đã từ chối": "background-color:#f9e8e6;color:#8c342a",
    "Chờ duyệt": "background-color:#fdf0d5;color:#704800",
}
OVERDUE_HELP = ("Quá hạn = hạn xử lý (cột K) trước ngày hôm nay và cột Kết quả xử lý (N) trống. Cột N trống chỉ cho biết nguồn không ghi kết quả; "
                "không chứng minh lỗi chưa được khắc phục. Quy tắc tính không thay đổi.")
WORK_AREA = "phan_loai_mang_viec"
WORK_AREA_KEY_PREFIX = "report_work_area_"
state = st.session_state
filters = state.setdefault("report_detail_filters", {})



def save_filter(name) -> None:
    filters[name] = state[f"report_widget_{name}"]
    state.report_table_page = 1


def clear_issue_restriction() -> None:
    state.pop("report_issue_ids", None)
    state.pop("report_issue_label", None)
    state.report_table_page = 1


def clear_filters() -> None:
    clear_issue_restriction()
    for key in list(state):
        if key.startswith((WORK_AREA_KEY_PREFIX, "report_widget_")):      # every filter widget, also those never changed
            state.pop(key)
    filters.clear()
    state.report_table_page = 1


def apply_request(request: dict) -> None:
    """The Phân tích dữ liệu page sends the filters behind a figure here: same projects, dates, categories, overdue rule; confirmed only."""
    clear_filters()
    state.report_projects = list(request.get("projects") or [])
    state.report_start, state.report_end = request.get("from"), request.get("to")
    if request.get("issue_ids") is not None:
        # An exact list of issues (by id, never by STT): the page shows these rows and no other, whatever the filters below say.
        state.report_issue_ids = frozenset(request["issue_ids"])
        state.report_issue_label = request.get("label") or "Lỗi từ trang Phân tích dữ liệu"
        state.report_show_details = True
        return
    if request.get("categories"):
        filters["phan_loai_hang_muc"] = list(request["categories"])
    if request.get("work_areas"):
        filters[WORK_AREA] = list(request["work_areas"])
    if request.get("overdue"):
        filters["quick"] = ["Quá hạn"]
    filters["status"] = ["confirmed"]
    state.report_show_details = True


if request := state.pop("report_open", None):
    apply_request(request)
show_details = state.get("report_show_details", False)


def render_report_widget(widget, name, label, **kwargs):
    key = f"report_widget_{name}"
    state.setdefault(key, filters.get(name, "" if name == "query" else []))
    return widget(label, key=key, on_change=save_filter, args=(name,), **kwargs)


def toggle_work_area(value: str | None, key: str) -> None:
    selected = list(filters.get(WORK_AREA, []))
    if state[key] and value not in selected:
        selected.append(value)
    if not state[key] and value in selected:
        selected.remove(value)
    filters[WORK_AREA] = selected
    state.report_table_page = 1


def render_work_areas(values: list[str | None]) -> None:
    selected = filters.get(WORK_AREA, [])
    title = f"Mảng việc ({len(selected)} đã chọn)" if selected else "Mảng việc"
    with st.expander(title):
        st.caption("Đánh dấu các mảng việc cần lọc.")
        with st.container(key="report_work_area_choices", height=min(260, 78 + 44 * len(values))):
            for value in values:
                token = sha256(value.encode()).hexdigest() if value is not None else "legacy"
                key = f"{WORK_AREA_KEY_PREFIX}{token}"
                state[key] = value in selected
                # Checkboxes render Markdown labels, while categories are plain source text.
                label = re.sub(r"([\\`*_{}\[\]()<>#+.!|~=-])", r"\\\1", category_label(value))
                st.checkbox(label, key=key, on_change=toggle_work_area, args=(value, key))
        if None in values:
            st.caption("Xem nguyên văn dữ liệu PDF cũ tại cột G của bảng chi tiết.")


page_heading("Báo cáo", "Thống kê lỗi, chi phí, trạng thái duyệt và xuất báo cáo tổng hợp.")
sessions, _, projects = context()
with st.container(key="report_filters"):
    project_col, start_col, end_col, status_col, details_slot, export_slot = st.columns(
        [1.6, 1, 1, 1.15, 1.15, 1.5], vertical_alignment="bottom", gap="small")
    project_ids = project_col.multiselect("Dự án", list(projects), format_func=lambda project_id: display_text(projects[project_id]),
                                          placeholder="Tất cả dự án", key="report_projects")
    start = start_col.date_input("Từ ngày", None, format="DD/MM/YYYY", key="report_start")
    end = end_col.date_input("Đến ngày", None, format="DD/MM/YYYY", key="report_end")
    resolved = status_col.selectbox("Tình trạng xử lý", ["Tất cả", "Đã xử lý", "Chưa xử lý"])
    details_slot.button("Ẩn chi tiết lỗi" if show_details else "Chi tiết lỗi",
                        icon=":material/table_view:", use_container_width=True,
                        on_click=lambda: state.update(report_show_details=not show_details))
if start and end and start > end:
    st.error("Ngày bắt đầu phải trước hoặc bằng ngày kết thúc.")
    st.stop()
try:
    with sessions() as session:
        base_rows = report_rows(session, project_ids, start, end,
                                {"Đã xử lý": True, "Chưa xử lý": False}.get(resolved))
        reference_date = session.scalar(select(func.current_date()))      # the date the overdue rule compares against
except SQLAlchemyError:
    st.error("Không tải được báo cáo. Hãy tải lại trang để thử lại.")
    st.stop()

if (restricted := state.get("report_issue_ids")) is not None:
    base_rows = [row for row in base_rows if row["_issue_id"] in restricted]
    banner, release = st.columns([4, 1], vertical_alignment="center", gap="small")
    banner.info(f"Đang xem {len(base_rows):,}/{len(restricted):,} lỗi từ trang Phân tích dữ liệu: {state.get('report_issue_label', '')}. "
                "Bảng và số liệu bên dưới chỉ gồm các lỗi này.", icon=":material/link:")
    release.button("Bỏ giới hạn", key="report_release_ids", icon=":material/close:", use_container_width=True, on_click=clear_issue_restriction)

# Screens and search use the Demo alias of the project name; the Excel export below keeps the stored value of column B.
stored_rows = {row["_issue_id"]: row for row in base_rows}
base_rows = [{**row, "du_an": display_project_name(row["du_an"])} for row in base_rows]

category_choices = {field: category_options(base_rows, field) for field in ADVANCED_FILTERS}
for field, choices in category_choices.items():
    if field in filters:
        selected = [value for value in filters[field] if value in choices]
        if selected != filters[field]:
            filters[field] = selected
            state.pop(f"report_widget_{field}", None)
            state.report_table_page = 1

summary = st.container()
details = st.container()
if show_details:
    with details.container(border=True, key="report_table"):
        st.subheader("Bảng chi tiết lỗi")
        search, more, result, prev, position, following = st.columns(
            [3, 1.2, 1.15, .4, .7, .4], gap="small", vertical_alignment="center")
        render_report_widget(search.text_input, "query", "Tìm trong bảng", label_visibility="collapsed",
                             placeholder="STT, dự án, vị trí, mô tả, phương án…")
        with more.popover("Bộ lọc", icon=":material/filter_list:"):
            render_report_widget(st.multiselect, "status", "Trạng thái duyệt", options=list(STATUS_FILTERS),
                                 format_func=STATUS_FILTERS.get, placeholder="Tất cả trạng thái")
            render_report_widget(st.multiselect, "quick", "Lọc nhanh", options=QUICK_FILTERS,
                                 placeholder="Tất cả")
            st.caption("Thiếu thông tin gồm STT, dự án, ngày ghi nhận, vị trí hoặc mô tả.")
            st.caption("Rê chuột lên nhãn dài để đọc đầy đủ. Nhãn sai hoặc thiếu dấu có thể "
                       "được đối chiếu với PDF gốc trong Duyệt dữ liệu.")
            for field, label in ADVANCED_FILTERS.items():
                values = category_choices[field]
                if values and field == WORK_AREA:
                    render_work_areas(values)
                elif values:
                    render_report_widget(st.multiselect, field, label, options=values,
                                         format_func=category_label, placeholder=f"Chọn {label.lower()}")
        table = st.container()

rows = filter_report(base_rows, filters.get("query", ""), filters.get("quick", []),
                     {field: filters.get(field, []) for field in ADVANCED_FILTERS}, filters.get("status", []))
confirmed = [row for row in rows if row["_status"] == "confirmed"]     # totals, charts and the A–T sheet: BU-confirmed only
active = [f'Tìm “{filters["query"].strip()}”'] if filters.get("query", "").strip() else []
active.extend(STATUS_FILTERS[code] for code in filters.get("status", []))
active.extend(filters.get("quick", []))
active.extend(f"{label}: {', '.join(map(category_label, filters[field]))}"
              for field, label in ADVANCED_FILTERS.items()
              if filters.get(field))
with summary:
    if active:
        with st.container(key="report_active_filters"):
            selected_filters, reset = st.columns([4, 1])
            selected_filters.caption("Đang áp dụng · " + " · ".join(active))
            reset.button("Xóa bộ lọc chi tiết", on_click=clear_filters)
    render_metrics((
        ("Tổng số lỗi", len(confirmed), "Chỉ tính lỗi BU đã xác nhận. Bảng chi tiết bên dưới có thêm lỗi chờ duyệt và đã từ chối."),
        ("Lỗi quá hạn", sum(bool(row["canh_bao_qua_han"]) for row in confirmed), OVERDUE_HELP),
        ("Chi phí xử lý", f'{sum(row["chi_phi_xu_ly"] or 0 for row in confirmed):,.2f} VNĐ'),
        ("Chi phí phát sinh 5 năm", f'{sum(row["chi_phi_phat_sinh_5_nam"] or 0 for row in confirmed):,.2f} VNĐ'),
    ))
    st.caption(f"Lỗi quá hạn: hạn xử lý (cột K) trước {reference_date:%d/%m/%Y} và cột Kết quả xử lý (N) trống. "
               "Cột N trống chỉ cho biết nguồn không ghi kết quả, không chứng minh lỗi chưa được khắc phục.")
    export_slot.download_button("Tải báo cáo Excel",
                                export_excel(document_order([stored_rows[row["_issue_id"]] for row in confirmed]),
                                             [stored_rows[row["_issue_id"]] for row in rows], LOCAL_TZ),
                                f"handover_{date.today().isoformat()}.xlsx",
                                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                type="primary", icon=":material/download:", use_container_width=True)
    st.caption("Sheet HANDOVER của file Excel giữ đúng 20 cột A–T và chỉ gồm lỗi đã xác nhận; trạng thái duyệt và lý do từ chối "
               "nằm ở sheet “Trạng thái duyệt”.")
    if not confirmed:
        st.info("Không có lỗi đã xác nhận khớp bộ lọc.")
    else:
        by_project = Counter(row["du_an"] or "Chưa có thông tin" for row in confirmed)
        by_month = Counter(row["thoi_gian_ghi_nhan"].strftime("%Y-%m")
                           for row in confirmed if row["thoi_gian_ghi_nhan"])
        project_chart, month_chart = st.columns([1, 1.3], gap="small")
        with project_chart.container(border=True):
            st.subheader("Phân bổ lỗi theo dự án")
            values = list(by_project.items())
            render_distribution(values, project_label_colors(values, projects, confirmed))
        with month_chart.container(border=True):
            st.subheader("Xu hướng lỗi theo tháng")
            if len(by_month) >= 2:
                st.area_chart(pd.Series(dict(sorted(by_month.items())), name="Số lỗi"),
                              height=220, color="#008455")
            elif by_month:
                (month, count), = by_month.items()      # one point draws nothing: say it instead of showing an empty chart
                st.caption(f"Mới có một tháng có dữ liệu ({month}: {count:,} lỗi) nên chưa vẽ xu hướng.")
            else:
                st.caption("Chưa có ngày ghi nhận trong phạm vi lọc.")

if show_details:
    pages = max(1, ceil(len(rows) / TABLE_SIZE))
    page = min(state.get("report_table_page", 1), pages)
    state.report_table_page = page
    result.caption(f"{len(rows)} kết quả")
    prev.button(":material/chevron_left:", key="report_prev", help="Trang trước",
                disabled=page == 1, on_click=lambda: state.update(report_table_page=page - 1))
    position.caption(f"{page} / {pages}")
    following.button(":material/chevron_right:", key="report_next", help="Trang sau",
                     disabled=page == pages, on_click=lambda: state.update(report_table_page=page + 1))
    first = (page - 1) * TABLE_SIZE
    if rows:
        shown = rows[first:first + TABLE_SIZE]
        frame = report_frame(shown)
        frame = pd.concat([frame.reset_index(drop=True),
                           pd.DataFrame([status_cells(row, LOCAL_TZ) for row in shown], columns=list(STATUS_COLUMNS))], axis=1)
        frame[frame.columns[0]] = frame[frame.columns[0]].astype("Int64")      # STT stays a whole number, blank when missing
        table.dataframe(frame.style.map(STATUS_TONE.get, subset=[STATUS_COLUMNS[0]]).format(na_rep=""),
                        hide_index=True, use_container_width=True,
                        column_config={**{frame.columns[index]: st.column_config.TextColumn(width="large")
                                          for index in (4, 7, 14, 17, 18, 19)},
                                       STATUS_COLUMNS[1]: st.column_config.TextColumn(width="large")})
    else:
        table.info("Không tìm thấy lỗi theo điều kiện đã chọn.")
