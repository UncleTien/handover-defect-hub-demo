import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from app.chart_colors import REVIEW_COLORS, project_label_colors
from app.ui import (BATCH_STATUS, REVIEW_STATUS, context, page_heading, render_distribution,
                    render_metrics, render_project_bars, render_workflow)
from repositories.overview_repository import overview_data, overview_months
from services.project_alias import display_project_name


def render_overview() -> None:
    title, period, action = st.columns([3.7, 1.05, 1], vertical_alignment="bottom", gap="small")
    with title:
        page_heading("Tổng quan nghiệm thu", "Theo dõi biên bản, tiến độ BU duyệt và dữ liệu báo cáo.")
    with action:
        if st.button("Tải PDF mới", icon=":material/upload_file:", type="primary",
                     use_container_width=True):
            st.switch_page("views/1_Upload.py")
    sessions, _, projects = context()
    try:
        with sessions() as session:
            months = overview_months(session)
            month = period.selectbox("Tháng tải tài liệu", [None, *months],
                                     format_func=lambda value: (value.strftime("Tháng %m/%Y")
                                                                if value else "Tất cả thời gian"))
            documents, statuses, by_project, recent = overview_data(session, month)
            by_project = [(display_project_name(name), count) for name, count in by_project]
    except SQLAlchemyError:
        st.error("Không tải được số liệu tổng quan. Hãy tải lại trang để thử lại.")
        return

    total = sum(statuses.values())
    confirmed = statuses.get("confirmed", 0)
    render_metrics((
        ("Tài liệu đã tải", documents), ("Lỗi đã trích xuất", total),
        ("Lỗi chờ duyệt", statuses.get("pending_review", 0)), ("Lỗi đã xác nhận", confirmed),
    ))
    progress, distribution = st.columns(2, gap="small")
    with progress.container(border=True):
        st.subheader("Tiến độ xác nhận")
        if total:
            render_distribution([(REVIEW_STATUS[key], statuses[key])
                                 for key in ("confirmed", "pending_review", "rejected") if statuses.get(key)],
                                REVIEW_COLORS, center=f"{confirmed / total:.0%}")
            st.caption(f"{confirmed:,} / {total:,} lỗi đã xác nhận ({confirmed / total:.0%})")
        else:
            st.info("Chưa có lỗi trích xuất. Tải PDF và xử lý để bắt đầu.")
    with distribution.container(border=True):
        st.subheader("Lỗi theo dự án")
        if by_project:
            render_project_bars(by_project, project_label_colors(by_project, projects))
        else:
            st.caption("Chưa có dữ liệu dự án để hiển thị.")

    workflow, recent_panel = st.columns(2, gap="small")
    with workflow.container(border=True):
        st.subheader("Quy trình xử lý")
        render_workflow()
    with recent_panel.container(border=True):
        title, link = st.columns([2, 1])
        title.subheader("Tài liệu gần đây")
        link.page_link("views/4_Data_Management.py", label="Xem tất cả",
                       icon=":material/arrow_forward:")
        if recent:
            st.dataframe([
                {"Tệp": batch.original_filename, "Dự án": projects.get(batch.project_id),
                 "Trạng thái": BATCH_STATUS.get(batch.status, batch.status),
                 "Ngày tải": batch.created_at}
                for batch in recent
            ], hide_index=True, use_container_width=True)
        else:
            st.info("Chưa có tài liệu trong hệ thống.")
