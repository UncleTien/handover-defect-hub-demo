import logging
from html import escape

import streamlit as st
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.chart_colors import color_scale
from config.settings import ConfigurationError, Settings
from models import Project
from repositories.session import create_sessions
from services.batch_progress import WorkflowStep
from services.batch_worker import BatchWorker
from services.project_alias import ProjectNames

LOGGER = logging.getLogger(__name__)

REVIEW_STATUS = {"pending_review": "Chờ duyệt", "confirmed": "Đã xác nhận",
                 "rejected": "Đã từ chối", "": "Tất cả"}
BATCH_STATUS = {"pending": "Chờ xử lý", "processing": "Đang xử lý",
                "completed": "Đã xử lý", "failed": "Xử lý lỗi"}
WORKFLOW = ("Tải PDF", "AI trích xuất", "BU duyệt", "Báo cáo và xuất Excel")
# Paths are relative to app/main.py, the entrypoint that owns st.navigation.
PAGE_UPLOAD = "views/1_Upload.py"
PAGE_REVIEW = "views/2_Review.py"
PAGE_BATCHES = "views/4_Data_Management.py"
PAGE_ANALYTICS = "views/5_Analytics.py"
PAGE_REPORT = "views/3_Dashboard.py"
STEP_STATE_LABEL = {"pending": "Chờ", "processing": "Đang xử lý", "completed": "Hoàn thành",
                    "failed": "Thất bại", "ready": "Sẵn sàng"}


def page_heading(title: str, description: str) -> None:
    with st.container(key="page_heading"):
        st.title(title)
        st.caption(description)


def render_workflow(active: int | None = None, steps: tuple[str, ...] = WORKFLOW) -> None:
    items = []
    for index, label in enumerate(steps, 1):
        current = ' aria-current="step"' if index == active else ""
        items.append(f"<li{current}><span>{index}</span>{label}</li>")
    st.html(f'<ol class="handover-workflow" style="--step-count:{len(steps)}" aria-label="Quy trình nghiệm thu">'
            + "".join(items) + "</ol>")


def render_tracker(steps: list[WorkflowStep]) -> None:
    """Three-step tracker; every state shown here comes from stored batch status."""
    cards = []
    for index, step in enumerate(steps, 1):
        marker = {"completed": "✓", "failed": "!", "ready": "→"}.get(step.state, str(index))
        spinner = '<i class="handover-track-spin" aria-hidden="true"></i>' if step.state == "processing" else ""
        cards.append(
            f'<li class="handover-track-{step.state}" data-step="{step.key}">'
            f'<span class="handover-track-mark">{spinner or marker}</span>'
            f'<div><strong>{escape(step.label)}</strong>'
            f'<small>{STEP_STATE_LABEL[step.state]} · {escape(step.detail)}</small></div></li>'
        )
    st.html('<ol class="handover-tracker" aria-label="Tiến trình xử lý tài liệu" aria-live="polite">'
            + "".join(cards) + "</ol>")


def render_metrics(metrics: tuple) -> None:
    """metrics: (label, value) or (label, value, help_text); the help text becomes the card's tooltip."""
    with st.container(key="handover_metrics"):
        for column, (label, value, *help_text) in zip(st.columns(len(metrics)), metrics):
            with column.container(border=True):
                st.metric(label, value, help=help_text[0] if help_text else None)


def render_status(label: str, tone: str) -> None:
    # Callers pass status labels from the constants above.
    st.html(f'<span class="handover-status handover-status-{tone}">{label}</span>')


@st.cache_resource
def sessions():
    return create_sessions()


@st.cache_resource
def batch_worker() -> BatchWorker:
    """One worker per server process so processing survives reruns and page changes."""
    return BatchWorker(sessions(), Settings.load())


def context():
    try:
        factory = sessions()
        settings = Settings.load()
        with factory() as session:
            projects = ProjectNames({p.id: p.ten_du_an for p in session.scalars(
                select(Project).order_by(Project.ten_du_an)
            )})
    except ConfigurationError as exc:
        st.error(str(exc))
        st.stop()
    except SQLAlchemyError:
        LOGGER.warning("database_unavailable")
        st.error("Không kết nối được dữ liệu. Kiểm tra PostgreSQL và migration.")
        st.stop()
    return factory, settings, projects


def render_distribution(values: list[tuple[str, int]], colors: dict[str, str],
                        center: str | None = None) -> None:
    """Render a compact donut with an accessible legend and value tooltips."""
    st.vega_lite_chart(
        spec={
            "data": {"values": [{"nhom": label, "so_loi": value} for label, value in values]},
            "height": 185,
            "layer": [
                {"mark": {"type": "arc", "innerRadius": 49, "outerRadius": 77,
                          "stroke": "#FFFFFF", "strokeWidth": 1.5},
                 "encoding": {
                     "theta": {"field": "so_loi", "type": "quantitative"},
                     "color": {"field": "nhom", "type": "nominal",
                               "scale": color_scale(values, colors),
                               "legend": {"title": None, "labelLimit": 175}},
                     "tooltip": [{"field": "nhom", "title": "Nhóm"},
                                 {"field": "so_loi", "title": "Số lỗi"}],
                 }},
                {"data": {"values": [{"total": center or str(sum(value for _, value in values))}]},
                 "mark": {"type": "text", "fontSize": 24, "fontWeight": "bold",
                          "color": "#152435"},
                 "encoding": {"text": {"field": "total", "type": "nominal"}}},
            ],
        },
        use_container_width=True,
    )


def render_project_bars(values: list[tuple[str, int]], colors: dict[str, str]) -> None:
    st.vega_lite_chart(
        spec={
            "data": {"values": [{"du_an": label, "so_loi": value} for label, value in values]},
            "height": max(195, 32 * len(values)),
            "mark": {"type": "bar", "cornerRadiusEnd": 3},
            "encoding": {
                "x": {"field": "so_loi", "type": "quantitative", "title": "Số lỗi",
                      "axis": {"tickMinStep": 1, "tickCount": min(6, 1 + max(v for _, v in values))}},
                "y": {"field": "du_an", "type": "nominal", "title": None,
                      "sort": "-x", "axis": {"labelLimit": 175, "labelOverlap": False}},
                "color": {"field": "du_an", "type": "nominal", "scale": color_scale(values, colors),
                          "legend": None},
                "tooltip": [{"field": "du_an", "title": "Dự án"},
                            {"field": "so_loi", "title": "Số lỗi"}],
            },
        },
        use_container_width=True,
    )
