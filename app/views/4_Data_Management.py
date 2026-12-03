from datetime import datetime, time, timedelta, timezone
from math import ceil

import pandas as pd
import streamlit as st
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.ui import BATCH_STATUS, context, page_heading
from models import Issue, UploadBatch

page_heading("Quản lý lượt tải", "Tra cứu trạng thái tài liệu và số lỗi còn chờ BU duyệt.")
sessions, settings, projects = context()
with st.container(key="batch_filters"):
    search_column, project_column, status_column, from_column, to_column = st.columns(
        [2, 1.25, 1.15, 1, 1], gap="small")
    search = search_column.text_input("Tìm tên tệp hoặc dự án").strip()
    project = project_column.selectbox("Dự án", [None, *projects],
                                       format_func=lambda value: projects.get(value, "Tất cả"))
    status = status_column.selectbox("Trạng thái xử lý", ["", *BATCH_STATUS],
                                     format_func=lambda value: BATCH_STATUS.get(value, "Tất cả"))
    start = from_column.date_input("Từ ngày", None, format="DD/MM/YYYY")
    end = to_column.date_input("Đến ngày", None, format="DD/MM/YYYY")
if start and end and start > end:
    st.error("Ngày bắt đầu phải trước hoặc bằng ngày kết thúc.")
    st.stop()
query = select(UploadBatch, func.count(Issue.id)).outerjoin(
    Issue, (Issue.batch_id == UploadBatch.id) & (Issue.review_status == "pending_review")
).group_by(UploadBatch.id).order_by(UploadBatch.created_at.desc())
if project:
    query = query.where(UploadBatch.project_id == project)
local_timezone = timezone(timedelta(hours=7))
if start:
    query = query.where(UploadBatch.created_at >= datetime.combine(start, time.min, local_timezone))
if end:
    query = query.where(UploadBatch.created_at <= datetime.combine(end, time.max, local_timezone))
if status:
    query = query.where(UploadBatch.status == status)
if search:
    # Projects are searched by the name the screen shows (the Demo alias), so typing what you see always works.
    wanted = search.casefold()
    named = [project_id for project_id, name in projects.items() if wanted in name.casefold()]
    query = query.where(or_(UploadBatch.original_filename.icontains(search, autoescape=True),
                            UploadBatch.project_id.in_(named)))
try:
    with sessions() as session:
        matches = session.execute(query).all()
        rows = [
            {"Tệp": batch.original_filename, "Dự án": projects.get(batch.project_id),
             "Trạng thái": BATCH_STATUS[batch.status], "Dòng chờ duyệt": count,
             "Người tải": batch.uploaded_by, "Ngày tải": batch.created_at.astimezone(local_timezone), "Mã lượt tải": str(batch.id)}
            for batch, count in matches
        ]
except SQLAlchemyError:
    st.error("Không tải được danh sách lượt tải. Hãy tải lại trang để thử lại.")
    st.stop()
if rows:
    with st.container(border=True, key="batch_table"):
        header, pager = st.columns([4, 1])
        header.subheader("Danh sách tài liệu")
        header.caption(f"{len(rows)} lượt tải khớp bộ lọc")
        page = pager.number_input("Trang", min_value=1, max_value=ceil(len(rows) / 25), value=1)
        first = (page - 1) * 25
        tone = {
            BATCH_STATUS["completed"]: "background-color:#dff3e9;color:#14503a",
            BATCH_STATUS["pending"]: "background-color:#fdf0d5;color:#704800",
            BATCH_STATUS["processing"]: "background-color:#e0eefb;color:#174a78",
            BATCH_STATUS["failed"]: "background-color:#f9e8e6;color:#8c342a",
        }
        frame = pd.DataFrame(rows[first:first + 25])
        styled = frame.style.map(tone.get, subset=["Trạng thái"])
        st.dataframe(styled, hide_index=True, use_container_width=True, height=360,
                     column_config={"Mã lượt tải": st.column_config.TextColumn(width="medium"),
                                    "Ngày tải": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm")})
    options = {batch.id: batch for batch, _ in matches}
    selected = st.selectbox("Tài liệu cần mở", options, index=None,
                            placeholder="Chọn một tài liệu",
                            format_func=lambda item: (
                                f"{options[item].original_filename} · {str(item)[:8]}"
                            ))
    if selected is not None:
        batch = options[selected]
        if batch.media_type == "application/pdf" and st.button(
            "Mở trạng thái tài liệu", icon=":material/open_in_new:"
        ):
            st.session_state.upload_open_batch = selected
            st.switch_page("views/1_Upload.py")
        if batch.status == "completed" and st.button("Mở Duyệt dữ liệu", icon=":material/fact_check:"):
            st.session_state.review_open_batch = selected
            st.switch_page("views/2_Review.py")
else:
    st.info("Không có lượt tải khớp bộ lọc.")
