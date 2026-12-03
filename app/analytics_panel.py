"""Page "Phân tích dữ liệu": the Executive Analytics Dashboard on BU-confirmed, valid data (BRD v2.2 §3.6, §3.7, process steps 5–8).

Layout, top to bottom: filters -> four figures (valid issues, overdue L, cost M, classified F) -> by project and month | overdue ring ->
cost M/P | structure F/G (two tabs) -> "Điều cần lưu ý" (the first finding of the decision analysis, the rest in an expander) -> collapsed
details for checking (projects table, overdue list, basis and limits). Team Data's validation, consistency check, quality assessment,
aggregation and decision analysis run in the background (services/team_data.py, services/dashboard_service.py) every time this page is
opened or a filter changes, with no button and no cache, so an issue the BU just confirmed shows on the next run; none of those steps,
logs or exclusion tables is drawn here.

Every figure comes from read-only SQL (PostgreSQL READ ONLY sessions, no AI, no provider call). No percentage "so với kỳ trước" is
shown because the system keeps no earlier period. Every "Xem lỗi" / "Mở Báo cáo" button hands the exact issue ids to the Báo cáo
page, never only a filter.
"""
from html import escape

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from app.ui import PAGE_REPORT, PAGE_REVIEW, page_heading
from config.settings import ConfigurationError, Settings, analytics_demo_url
from models import Issue
from repositories import dashboard_repository as repo
from repositories.dashboard_repository import NO_CATEGORY, NO_G, DashFilters
from repositories.session import create_readonly_sessions
from services import dashboard_service as svc
from services.project_alias import display_project_name

REAL, DEMO = "real", "demo"
MODE_LABEL = {REAL: "Dữ liệu thật", DEMO: "Demo (dữ liệu tổng hợp)"}
BAR_COLOR = "#15803D"          # one hue for one measure
OVERDUE_ROWS = 300
OVERDUE_SHOWN = 100


# ------------------------------------------------------------------ connections: one factory per database, never shared
@st.cache_resource
def real_sessions():
    return create_readonly_sessions()


@st.cache_resource
def demo_sessions(url: str):
    return create_readonly_sessions(url)


# ------------------------------------------------------------------ small building blocks
def note(text: str, warn: bool = False) -> None:
    st.html(f'<div class="handover-an-{"warn" if warn else "note"}">{escape(text)}</div>')


def empty_state(title: str, reason: str) -> None:
    st.html(f'<div class="handover-an-empty"><strong>{escape(title)}</strong><span>{escape(reason)}</span></div>')


def demo_banner() -> None:
    st.html('<div class="handover-an-demo" role="status"><strong>DỮ LIỆU TỔNG HỢP</strong> · Đang xem cơ sở dữ liệu Demo do chương trình sinh. '
            'Không phải dữ liệu thật, không dùng để kết luận về dự án.</div>')


def hbar(rows: list[tuple[str, float]], x_title: str, *, value_format: str = "d", tooltip: str = "Giá trị") -> None:
    labels = [label for label, _ in rows]
    axis = {"format": value_format, **({"tickMinStep": 1} if value_format == "d" else {})}
    st.vega_lite_chart(
        spec={"data": {"values": [{"nhan": label, "gia_tri": value} for label, value in rows]}, "height": 34 * len(rows) + 95, **TRANSPARENT,   # axes sit inside the height
              "mark": {"type": "bar", "cornerRadiusEnd": 3, "color": BAR_COLOR, "height": {"band": 0.6}},
              "encoding": {"x": {"field": "gia_tri", "type": "quantitative", "title": x_title, "scale": {"domainMin": 0}, "axis": axis},
                           "y": {"field": "nhan", "type": "nominal", "title": None, "sort": labels, "axis": {"labelLimit": 230, "labelOverlap": False}},
                           "tooltip": [{"field": "nhan", "title": "Mục"}, {"field": "gia_tri", "title": tooltip, "format": ","}]}},
        use_container_width=True)


# ------------------------------------------------------------------ hand-off to the other pages
def open_in_report(link: svc.ReportLink) -> None:
    """The Báo cáo page shows exactly these issues (by issue id) until the reader removes the restriction there."""
    st.session_state.report_open = {"issue_ids": link.issue_ids, "label": link.label, "projects": link.project_ids}
    st.switch_page(PAGE_REPORT)


def open_in_review(row: repo.SourceRow) -> None:
    st.session_state.review_open_batch = row.batch_id
    st.session_state.review_open_status = "confirmed"
    # The STT finds the row in its document; a row without STT is found by the start of its own text.
    st.session_state.review_open_search = str(row.stt) if row.stt is not None else " ".join((row.description or "").split())[:60]
    st.switch_page(PAGE_REVIEW)


def link_button(label: str, key: str, link: svc.ReportLink) -> None:
    if st.button(label, key=key, icon=":material/bar_chart:", disabled=not link.issue_ids):
        open_in_report(link)


def lazy_link_button(label: str, key: str, session, f: DashFilters, text: str, *conditions, project_ids=()) -> None:
    """A button whose issue ids are fetched only when it is pressed (one query), for tables the reader can select from."""
    if st.button(label, key=key, icon=":material/bar_chart:"):
        open_in_report(svc.ReportLink(repo.issue_ids(session, f, *conditions), text, tuple(project_ids)))


# ------------------------------------------------------------------ mode and filters
def choose_mode(key: str = "an_mode") -> tuple[str, object]:
    try:
        demo_url = analytics_demo_url()
    except ConfigurationError as error:
        st.error(f"Cấu hình Demo không hợp lệ: {error} Chỉ dùng chế độ dữ liệu thật.")
        demo_url = None
    mode = REAL
    if demo_url:
        mode = st.radio("Nguồn dữ liệu", [REAL, DEMO], format_func=MODE_LABEL.get, horizontal=True, key=key)
    return mode, (demo_sessions(demo_url) if mode == DEMO else real_sessions())


def clear_filters(mode: str, prefix: str = "an") -> None:
    """Set every filter widget back to empty. Assigning (not deleting) is what makes the browser show the reset for date inputs too."""
    for name in ("projects", "batches", "cats", "works"):
        st.session_state[f"{prefix}_{mode}_{name}"] = []
    for name in ("from", "to"):
        st.session_state[f"{prefix}_{mode}_{name}"] = None


def filter_bar(session, mode: str, prefix: str = "an") -> tuple[DashFilters, list[str]]:
    """Project and record date in the open; document, category (F) and work area (G) in a popover. The mode is part of every key, so a
    Demo selection can never leak into the real view or the reverse. Returns the filters and the chips that describe them."""
    state = st.session_state
    key = lambda name: f"{prefix}_{mode}_{name}"
    names = {project_id: display_project_name(name) for project_id, name, _ in repo.project_options(session)}
    state[key("projects")] = [p for p in state.get(key("projects"), []) if p in names]
    batches = {batch_id: (name, n) for batch_id, name, n in repo.batch_options(session, tuple(state[key("projects")]))}
    state[key("batches")] = [b for b in state.get(key("batches"), []) if b in batches]
    with st.container(key="an_filters", border=True):
        first, second, third, more, clear = st.columns([2, 1, 1, 1.1, .9], gap="small", vertical_alignment="bottom")
        chosen_projects = first.multiselect("Dự án", list(names), key=key("projects"), placeholder="Tất cả dự án", format_func=names.get)
        record_from = second.date_input("Ghi nhận từ", value=None, key=key("from"), format="DD/MM/YYYY")
        record_to = third.date_input("Ghi nhận đến", value=None, key=key("to"), format="DD/MM/YYYY")
        if record_from and record_to and record_from > record_to:
            st.error("Ngày bắt đầu phải trước hoặc bằng ngày kết thúc.")
            st.stop()
        base = DashFilters(tuple(chosen_projects), tuple(state[key("batches")]), record_from, record_to)
        cat_counts = dict(repo.category_options(session, base))
        state[key("cats")] = [c for c in state.get(key("cats"), []) if c in cat_counts]
        g_counts = dict(repo.work_area_options(session, base))
        state[key("works")] = [g for g in state.get(key("works"), []) if g in g_counts]
        with more.popover("Lọc thêm", icon=":material/tune:", use_container_width=True):
            chosen_batches = st.multiselect("Tài liệu nguồn", list(batches), key=key("batches"), placeholder="Tất cả tài liệu",
                                            format_func=lambda b: f"{batches[b][0]} · {batches[b][1]} lỗi")
            chosen_cats = st.multiselect("Hạng mục (cột F)", list(cat_counts), key=key("cats"), placeholder="Tất cả hạng mục",
                                         format_func=lambda v: f"{'(Chưa phân loại)' if v == NO_CATEGORY else v} ({cat_counts[v]})")
            chosen_works = st.multiselect("Mảng việc (cột G)", list(g_counts), key=key("works"), placeholder="Tất cả mảng việc",
                                          format_func=lambda v: f"{'(Chưa phân loại)' if v == NO_G else v} ({g_counts[v]})")
        clear.button("Xóa bộ lọc", key=key("clear"), use_container_width=True, on_click=clear_filters, args=(mode, prefix))
    chips = []
    if chosen_projects:
        chips.append("Dự án: " + ", ".join(names[p] for p in chosen_projects))
    if chosen_batches:
        chips.append("Tài liệu: " + ", ".join(batches[b][0] for b in chosen_batches))
    if record_from or record_to:
        chips.append("Ghi nhận " + (f"từ {record_from:%d/%m/%Y} " if record_from else "") + (f"đến {record_to:%d/%m/%Y}" if record_to else ""))
    if chosen_cats:
        chips.append("Hạng mục: " + ", ".join("(Chưa phân loại)" if c == NO_CATEGORY else c for c in chosen_cats))
    if chosen_works:
        chips.append("Mảng việc: " + ", ".join("(Chưa phân loại)" if g == NO_G else g for g in chosen_works))
    return DashFilters(tuple(chosen_projects), tuple(chosen_batches), record_from, record_to, tuple(chosen_cats), tuple(chosen_works)), chips


# ------------------------------------------------------------------ small HTML building blocks
def icon(name: str) -> str:
    """A glyph drawn by the stylesheet (`.handover-ic-<name>`); st.html removes inline svg."""
    return f'<span class="handover-ic handover-ic-{name}" aria-hidden="true"></span>'


def card_head(title: str, glyph: str, aside: str = "") -> None:
    st.html(f'<div class="handover-an-head"><span class="handover-an-head-icon">{icon(glyph)}</span><span class="handover-an-head-title">{escape(title)}</span>'
            + (f'<span class="handover-an-head-aside">{escape(aside)}</span>' if aside else "") + "</div>")


def donut(slices: list[tuple[str, int, str]], center: str, caption: str, denominator: int) -> str:
    """A ring with the total in the middle and a legend (count and share of `denominator`). Slices with 0 are left out."""
    slices = [item for item in slices if item[1] > 0]
    stops, start = [], 0.0
    for _, count, color in slices:
        end = start + 100 * count / denominator
        stops.append(f"{color} {start:.3f}% {min(end, 100):.3f}%")
        start = end
    legend = "".join(f'<li><i style="background:{color}"></i><span>{escape(label)}</span>'
                     f'<small><b>{count:,}</b> lỗi · {svc.percent(count, denominator) or "—"}</small></li>' for label, count, color in slices)
    label = "; ".join(f"{name}: {count:,}" for name, count, _ in slices)
    return (f'<div class="handover-donut-wrap"><div class="handover-donut" role="img" aria-label="{escape(caption)} {escape(center)}. {escape(label)}" '
            f'style="background: conic-gradient({", ".join(stops)})"><div class="handover-donut-hole"><strong>{escape(center)}</strong>'
            f'<span>{escape(caption)}</span></div></div><ul class="handover-donut-legend">{legend}</ul></div>')


# ------------------------------------------------------------------ header numbers: four cards
def render_scope(board: svc.Dashboard, chips: list[str]) -> None:
    s = board.scope
    span = f" · ghi nhận {s.record_min:%d/%m/%Y} – {s.record_max:%d/%m/%Y}" if s.record_min and s.record_max else ""
    parts = [f"Phạm vi: {s.valid:,} lỗi hợp lệ{span}", f"cập nhật {board.computed_at.astimezone():%d/%m/%Y %H:%M}"]
    if s.excluded_by_date:
        parts.append(f"{s.excluded_by_date:,} lỗi chưa có ngày ghi nhận nên không nằm trong khoảng ngày đã chọn")
    st.html(f'<div class="handover-an-scopeline" role="status">{escape(" · ".join(parts))}</div>')


def kpi_card(tone: str, glyph: str, label: str, value: str, sub: str, help_text: str) -> str:
    return (f'<div class="handover-kpi handover-kpi-{tone}" title="{escape(help_text, quote=True)}"><span class="handover-kpi-icon">{icon(glyph)}</span>'
            f'<div class="handover-kpi-body"><span class="handover-kpi-label">{escape(label)}</span><strong class="handover-kpi-value">{escape(value)}</strong>'
            f'<span class="handover-kpi-sub">{escape(sub)}</span></div></div>')


def render_kpis(board: svc.Dashboard) -> None:
    """No "so với kỳ trước": the system keeps no earlier period to compare with, so the second line is the denominator or coverage."""
    n, c, cat = board.scope.valid, board.costs, board.category
    overdue_sub = (f"lỗi có hạn xử lý (K) · {svc.percent(board.overdue_total, board.overdue_with_deadline)}"
                   + (f" · BU điều chỉnh L ở {board.adjusted_total:,} lỗi" if board.adjusted_total else "")
                   if board.overdue_with_deadline else "Chưa có lỗi nào có hạn xử lý")
    cards = (
        ("green", "doc", "Lỗi đã xác nhận hợp lệ", f"{n:,}", f"Từ {board.scope.documents:,} tài liệu · {board.scope.projects:,} dự án",
         "Lỗi BU đã xác nhận, thuộc tài liệu đã xử lý xong, có dự án và mô tả, không phải bản trùng do upload lại. Lỗi chờ duyệt hoặc đã từ chối không được tính."),
        ("amber", "clock", "Cảnh báo quá hạn (cột L)", f"{board.overdue_total:,} / {board.overdue_with_deadline:,}" if board.overdue_with_deadline else "—",
         overdue_sub,
         "Hạn xử lý (K) đã qua và Kết quả xử lý (N) còn trống, hoặc điều chỉnh có lý do của BU. Mẫu số là lỗi có hạn xử lý. "
         "N trống chỉ cho biết biên bản không ghi kết quả; không chứng minh lỗi chưa khắc phục."),
        ("blue", "coins", "Chi phí xử lý đã ghi nhận (M)", svc.money_short(c.m_total) if c.m_issues else "Chưa có dữ liệu",
         f"{c.m_issues:,}/{n:,} lỗi có dữ liệu" + (" · chưa đầy đủ" if c.m_partial else ""),
         "Tổng cột M của các lỗi có giá trị (kể cả 0). Lỗi chưa có giá trị không được tính là 0, nên đây không phải tổng chi phí đầy đủ khi dữ liệu còn thiếu."),
        ("violet", "tag", "Đã phân loại hạng mục (F)", f"{cat.classified:,} / {n:,}",
         f"{svc.percent(cat.classified, n) or '0%'} lỗi hợp lệ đã có hạng mục F",
         "Số lỗi hợp lệ đã có giá trị ở cột F (hạng mục). Cột G (mảng việc) là phân loại khác, xem ở biểu đồ Cơ cấu F/G."))
    with st.container(key="an_kpis"):
        for column, card in zip(st.columns(4, gap="small"), cards):
            with column:
                st.html(kpi_card(*card))


# ------------------------------------------------------------------ D1. by project and month
MONTH_COLORS = ("#0F6B45", "#8FD3A8", "#2F6FDE", "#F59E0B", "#8B5CF6", "#64748B")
MAX_MONTH_SERIES = len(MONTH_COLORS)
MAX_PROJECTS_SHOWN = 8
INK = "#26323d"
TRANSPARENT = {"background": "transparent", "view": {"fill": "transparent", "stroke": "transparent"}}
GRID = "#e6ecef"


def _axes(x_title=None, y_title=None, label_angle=0) -> dict:
    return {"x": {"axis": {"labelAngle": label_angle, "labelLimit": 170, "labelPadding": 6, "ticks": False, "domainColor": "#c9d4da", "labelColor": INK}},
            "y": {"axis": {"tickMinStep": 1, "format": "d", "grid": True, "gridColor": GRID, "domain": False, "ticks": False, "labelColor": "#506275",
                           "title": y_title}}}


def render_project_months(session, board: svc.Dashboard, f: DashFilters, mode: str) -> None:
    with st.container(border=True, key=f"an_{mode}_card_projects"):
        card_head("Theo dự án và tháng", "bars", "Số lỗi hợp lệ theo tháng ghi nhận")
        if not board.months:
            empty_state("Chưa có ngày ghi nhận", "Các lỗi trong phạm vi này chưa có ngày ghi nhận (cột Thời gian ghi nhận), nên chưa thể phân bố theo tháng.")
            return
        months = sorted({month for month, *_ in board.months})
        names = {pid: display_project_name(name) for _, pid, name, _ in board.months}
        totals: dict = {}
        for _, pid, _, count in board.months:
            totals[pid] = totals.get(pid, 0) + count
        order = sorted(totals, key=lambda pid: (-totals[pid], names[pid]))
        shown = order[:MAX_PROJECTS_SHOWN]
        month_label = {month: f"Tháng {month:%m/%Y}" for month in months}
        axes = _axes()
        if len(months) > MAX_MONTH_SERIES:
            # Too many months for one colour each: one bar per month for the whole scope; narrowing the dates brings the projects back.
            per_month = {}
            for month, _, _, count in board.months:
                per_month[month] = per_month.get(month, 0) + count
            values = [{"thang": f"{month:%m/%Y}", "so_loi": per_month[month]} for month in months]
            st.vega_lite_chart(spec={"data": {"values": values}, "height": 270, **TRANSPARENT, "encoding": {"x": {"field": "thang", "type": "ordinal", "title": None, "sort": [v["thang"] for v in values],
                                                                                           **axes["x"]},
                                                                                     "y": {"field": "so_loi", "type": "quantitative", "title": None, "stack": None, **axes["y"]}},
                                     "layer": [{"mark": {"type": "bar", "cornerRadiusEnd": 3, "color": MONTH_COLORS[0], "tooltip": True, "width": {"band": .6}}},
                                               {"mark": {"type": "text", "dy": -7, "fontSize": 11, "color": INK}, "encoding": {"text": {"field": "so_loi"}}}]},
                               use_container_width=True)
            st.caption(f"Có {len(months)} tháng ghi nhận nên biểu đồ gộp các dự án theo tháng. Chọn khoảng ngày ngắn hơn để so sánh từng dự án.")
        else:
            values = [{"du_an": names[pid], "thang": month_label[month], "so_loi": count} for month, pid, _, count in board.months if pid in shown]
            domain = [month_label[m] for m in months]
            single = len(months) == 1
            if max(len(names[pid]) for pid in shown) > 14:        # long names are tilted, not skipped
                axes["x"]["axis"] = {**axes["x"]["axis"], "labelAngle": -30, "labelAlign": "right", "labelBaseline": "top", "labelLimit": 190, "labelOverlap": False}
                padding = {"left": 60, "right": 10, "top": 10, "bottom": 5}
            else:
                padding = {"left": 5, "right": 10, "top": 10, "bottom": 5}
            offset = {} if single else {"xOffset": {"field": "thang", "sort": domain}}
            bar = {"mark": {"type": "bar", "cornerRadiusEnd": 3, "tooltip": True, **({"width": {"band": .45}} if single else {})},
                   "encoding": {**offset,
                                "color": {"field": "thang", "type": "nominal", "title": None, "sort": domain,
                                          "scale": {"domain": domain, "range": list(MONTH_COLORS[:len(months)])},
                                          "legend": None if single else {"orient": "top", "symbolType": "square", "labelColor": INK, "labelFontSize": 12}},
                                "tooltip": [{"field": "du_an", "title": "Dự án"}, {"field": "thang", "title": "Tháng"}, {"field": "so_loi", "title": "Số lỗi"}]}}
            text = {"mark": {"type": "text", "dy": -7, "fontSize": 11, "color": INK},
                    "encoding": {**offset, "text": {"field": "so_loi"}}}
            spec = {"data": {"values": values}, "height": 270, "padding": padding, **TRANSPARENT,
                    "encoding": {"x": {"field": "du_an", "type": "nominal", "title": None, "sort": [names[pid] for pid in shown], **axes["x"]},
                                 "y": {"field": "so_loi", "type": "quantitative", "title": None, "stack": None, **axes["y"]}},
                    "layer": [bar, text]}
            st.vega_lite_chart(spec=spec, use_container_width=True)
            if single:
                st.caption(f"Chỉ có dữ liệu của tháng {months[0]:%m/%Y}, nên chưa thể xem phân bố theo thời gian.")
            if len(order) > MAX_PROJECTS_SHOWN:
                st.caption(f"Biểu đồ hiển thị {MAX_PROJECTS_SHOWN}/{len(order)} dự án có nhiều lỗi nhất; xem đủ ở mục Chi tiết theo dự án.")
            pick, button = st.columns([1.8, 1.4], gap="small", vertical_alignment="bottom")
            chosen = pick.selectbox("Mở danh sách lỗi của dự án", shown, index=None, key=f"an_{mode}_pm_project", placeholder="Chọn một dự án",
                                    format_func=lambda pid: f"{names[pid]} · {totals[pid]:,} lỗi")
            with button:
                if chosen:
                    lazy_link_button(f"Xem {totals[chosen]:,} lỗi trong Báo cáo", f"an_{mode}_pm_open", session, f, names[chosen],
                                     Issue.project_id == chosen, Issue.thoi_gian_ghi_nhan.is_not(None), project_ids=(chosen,))
                else:
                    st.button("Xem lỗi trong Báo cáo", key=f"an_{mode}_pm_open_off", icon=":material/bar_chart:", disabled=True)
        if board.months_missing:
            st.caption(f"{board.months_missing:,} lỗi chưa có ngày ghi nhận nên không nằm trong biểu đồ.")


# ------------------------------------------------------------------ D2. overdue
OVERDUE_COLORS = ("#F8B365", "#C2560A", "#9AA7B2")


def render_overdue_ring(board: svc.Dashboard, mode: str) -> None:
    with st.container(border=True, key=f"an_{mode}_card_overdue"):
        card_head("Quá hạn", "ring", "Cột L")
        if not board.overdue_with_deadline:
            empty_state("Chưa có lỗi nào có hạn xử lý", "Không thể xét quá hạn khi cột Hạn xử lý (K) còn trống; mẫu số của chỉ số này là lỗi có hạn xử lý.")
            return
        if not board.overdue_total:
            empty_state("Không có lỗi có cảnh báo quá hạn", f"Mọi lỗi có hạn xử lý ({board.overdue_with_deadline:,}) chưa quá hạn hoặc đã có kết quả.")
            return
        within_30 = board.aging[0][1] if board.aging else 0
        beyond_30 = sum(count for _, count in board.aging[1:])
        by_adjustment = board.overdue_total - within_30 - beyond_30        # BU marked overdue although K has not passed
        slices = [("Quá hạn 1–30 ngày", within_30, OVERDUE_COLORS[0]), ("Quá hạn trên 30 ngày", beyond_30, OVERDUE_COLORS[1]),
                  ("BU điều chỉnh, hạn chưa qua", by_adjustment, OVERDUE_COLORS[2])]
        st.html(donut(slices, f"{board.overdue_total:,}", "lỗi quá hạn", board.overdue_total))
        st.caption(f"Trên {board.overdue_with_deadline:,} lỗi có hạn xử lý. Quá hạn = hạn K đã qua và chưa ghi kết quả N, tính đến {board.today:%d/%m/%Y}; "
                   "chưa đủ căn cứ để nói lỗi chưa được khắc phục.")
        link_button(f"Xem {board.overdue_total:,} lỗi quá hạn", f"an_{mode}_ring_open",
                    svc.ReportLink(board.kpis["overdue"].issue_ids, "Mọi lỗi có cảnh báo quá hạn"))


# ------------------------------------------------------------------ E1. cost M / P
COST_COLORS = {"M": "#2F6FDE", "P": "#14A3B8"}


def render_costs(board: svc.Dashboard, mode: str) -> None:
    c, n = board.costs, board.scope.valid
    with st.container(border=True, key=f"an_{mode}_card_cost"):
        card_head("Chi phí M / P", "coins", "Đã ghi nhận, không cộng M với P")
        if not c.m_issues and not c.p_issues:
            empty_state("Chưa có dữ liệu chi phí", f"Không lỗi nào trong {n:,} lỗi hợp lệ có giá trị ở cột M hoặc P. Ô trống không được coi là 0.")
        else:
            biggest = max(c.m_total, c.p_total)
            divisor, unit = (10 ** 9, "tỷ VNĐ") if biggest >= 10 ** 9 else (10 ** 6, "triệu VNĐ") if biggest >= 10 ** 6 else (1, "VNĐ")
            rows = [{"loai": label, "gia_tri": float(total) / divisor if issues else 0, "nhan": svc.money_short(total) if issues else "Chưa có dữ liệu",
                     "co": bool(issues), "phu": f"{issues:,}/{n:,} lỗi có dữ liệu", "ma": letter}
                    for label, letter, total, issues in (("Chi phí xử lý (M)", "M", c.m_total, c.m_issues),
                                                         ("Chi phí phát sinh 5 năm (P)", "P", c.p_total, c.p_issues))]
            order = [row["loai"] for row in rows]
            st.vega_lite_chart(
                spec={"data": {"values": rows}, "height": 230, **TRANSPARENT,
                      "encoding": {"x": {"field": "loai", "type": "nominal", "title": None, "sort": order, **_axes()["x"]},
                                   "y": {"field": "gia_tri", "type": "quantitative", "title": unit, "stack": None, "scale": {"domainMin": 0, "domainMax": max(row["gia_tri"] for row in rows) * 1.22},
                                         "axis": {"grid": True, "gridColor": GRID, "domain": False, "ticks": False, "labelColor": "#506275", "format": "~s" if divisor == 1 else "~f"}}},
                      "layer": [{"transform": [{"filter": "datum.co"}],
                                 "mark": {"type": "bar", "cornerRadiusEnd": 3, "tooltip": True, "width": {"band": .45}},
                                 "encoding": {"color": {"field": "ma", "type": "nominal", "legend": None,
                                                        "scale": {"domain": ["M", "P"], "range": [COST_COLORS["M"], COST_COLORS["P"]]}},
                                              "tooltip": [{"field": "loai", "title": "Khoản"}, {"field": "nhan", "title": "Đã ghi nhận"}, {"field": "phu", "title": "Độ bao phủ"}]}},
                                {"mark": {"type": "text", "dy": -8, "fontSize": 12, "fontWeight": 600, "color": INK}, "encoding": {"text": {"field": "nhan"}}}]},
                use_container_width=True)
        for letter, issues, partial in (("M", c.m_issues, c.m_partial), ("P", c.p_issues, c.p_partial)):
            name = "Chi phí xử lý (M)" if letter == "M" else "Chi phí phát sinh 5 năm (P)"
            st.caption(f"{name}: " + (f"{svc.with_share(issues, n)} lỗi có dữ liệu" + (" · tổng chưa đầy đủ" if partial else "") if issues else "chưa có dữ liệu"))
        first, second = st.columns(2, gap="small")
        with first:
            link_button("Xem lỗi có chi phí xử lý", f"an_{mode}_cost_m", svc.ReportLink(board.kpis["cost_m"].issue_ids, "Lỗi đã có chi phí xử lý (M)"))
        with second:
            link_button("Xem lỗi có chi phí phát sinh", f"an_{mode}_cost_p", svc.ReportLink(board.kpis["cost_p"].issue_ids, "Lỗi đã có chi phí phát sinh (P)"))


# ------------------------------------------------------------------ E2. F / G structure (two columns, never one pie that adds them)
CLASS_COLORS = ("#0F6B45", "#2F6FDE", "#F59E0B", "#8B5CF6", "#14A3B8", "#64748B")
MAX_DONUT_VALUES = len(CLASS_COLORS)


def render_classification(letter: str, title: str, result, link_key: str, link: svc.ReportLink) -> None:
    st.caption(f"{svc.with_share(result.classified, result.valid)} lỗi hợp lệ đã có {letter} · {result.unclassified:,} chưa phân loại")
    if not result.classified:
        empty_state(f"Chưa có lỗi nào được phân loại theo cột {letter}", "Không đoán và không điền bằng AI; BU phân loại khi duyệt.")
        return
    if len(result.rows) <= MAX_DONUT_VALUES:
        slices = [(label, count, CLASS_COLORS[i]) for i, (label, count) in enumerate(result.rows)]
        st.html(donut(slices, f"{result.classified:,}", "lỗi đã phân loại", result.classified))
    else:
        hbar(list(result.rows[:10]), "Số lỗi hợp lệ", tooltip="Số lỗi")
        st.caption(f"Hiển thị 10/{len(result.rows)} giá trị có nhiều lỗi nhất; tỷ lệ tính trên {result.classified:,} lỗi đã phân loại.")
    if result.classified < svc.SMALL_SAMPLE:
        st.caption(f"Mẫu số nhỏ (dưới {svc.SMALL_SAMPLE}): chỉ đọc như phân bố quan sát được.")
    if letter == "G" and result.unreviewed_legacy:
        st.caption(f"{result.unreviewed_legacy:,} lỗi có giá trị G đọc từ lần xử lý PDF cũ mà BU chưa sửa nên chưa được tính là đã phân loại.")
    link_button(f"Xem lỗi đã có {letter}", link_key, link)


def render_structure(board: svc.Dashboard, mode: str) -> None:
    with st.container(border=True, key=f"an_{mode}_card_structure"):
        card_head("Cơ cấu F / G", "pie", "Hai cột phân loại riêng")
        f_tab, g_tab = st.tabs(["Theo hạng mục F", "Theo mảng việc G"])
        with f_tab:
            render_classification("F", "Hạng mục", board.category, f"an_{mode}_cat",
                                  svc.ReportLink(board.kpis["category"].issue_ids, "Lỗi đã có hạng mục (F)"))
        with g_tab:
            render_classification("G", "Mảng việc", board.work_area, f"an_{mode}_work",
                                  svc.ReportLink(board.kpis["work_area"].issue_ids, "Lỗi đã có mảng việc (G)"))


# ------------------------------------------------------------------ F. "Điều cần lưu ý" (the decision analysis, short)
def render_attention(board: svc.Dashboard, mode: str) -> None:
    r = board.readiness
    findings = board.findings
    with st.container(border=True, key=f"an_{mode}_attention"):
        if not findings:
            st.html(f'<div class="handover-an-attn"><span class="handover-an-attn-icon">{icon("bulb")}</span><div class="handover-an-attn-body">'
                    f'<div class="handover-an-attn-top"><strong>Điều cần lưu ý</strong><span class="handover-an-pill handover-an-pill-{r.level}">{escape(r.label)}</span></div>'
                    f'<p>{escape(r.summary)}</p><p class="handover-an-attn-basis">Điều này chưa bảo đảm dữ liệu hoàn toàn chính xác; báo cáo vẫn cần người có thẩm quyền đối chiếu bằng chứng.</p>'
                    "</div></div>")
            return
        first = findings[0]
        st.html(f'<div class="handover-an-attn"><span class="handover-an-attn-icon">{icon("bulb")}</span><div class="handover-an-attn-body">'
                f'<div class="handover-an-attn-top"><strong>Điều cần lưu ý</strong><span class="handover-an-pill handover-an-pill-{r.level}">{escape(r.label)}</span></div>'
                f'<p class="handover-an-attn-title">{escape(first.title)}</p><p>{escape(first.description)}</p>'
                f'<p class="handover-an-attn-sub"><b>Đề xuất:</b> {escape(first.recommended_action)}</p>'
                f'<p class="handover-an-attn-basis">Căn cứ: {escape(first.evidence)} · {len(first.affected_issue_ids):,} lỗi, {len(first.affected_project_ids):,} dự án</p>'
                "</div></div>")
        render_finding_links(first, mode, primary=True)
        rest = findings[1:]
        if rest:
            with st.expander(f"Xem thêm {len(rest)} điều cần lưu ý"):
                for item in rest:
                    st.markdown(f"**{item.title}.** {item.description}  \n*Đề xuất:* {item.recommended_action}  \n"
                                f"<small>Căn cứ: {item.evidence} · {len(item.affected_issue_ids):,} lỗi, {len(item.affected_project_ids):,} dự án · "
                                f"giới hạn: {item.data_limitations}</small>", unsafe_allow_html=True)
                    render_finding_links(item, mode)
                    st.divider()


def render_finding_links(item, mode: str, primary: bool = False) -> None:
    """One "Mở Báo cáo" button for the whole set the finding rests on, plus the narrower lists it names (each opens exact issue ids)."""
    if not item.links and not item.affected_issue_ids:
        return
    whole = svc.ReportLink(item.affected_issue_ids, item.title, item.affected_project_ids if len(item.affected_project_ids) == 1 else ())
    buttons = [(f"Mở Báo cáo · {len(whole.issue_ids):,} lỗi", whole)] + [(label, link) for label, link in item.links if set(link.issue_ids) != set(whole.issue_ids)]
    for column, (number, (label, link)) in zip(st.columns(min(len(buttons), 3), gap="small"), enumerate(buttons[:3])):
        with column:
            if st.button(label, key=f"an_{mode}_point_{item.category}_{number}", icon=":material/bar_chart:", disabled=not link.issue_ids,
                         type="primary" if primary and number == 0 else "secondary", use_container_width=True):
                open_in_report(link)


# ------------------------------------------------------------------ details for checking (collapsed)
def render_projects(session, board: svc.Dashboard, f: DashFilters, mode: str) -> None:
    st.caption("Mỗi cột có mẫu số riêng. Số lỗi nhiều hơn chưa có nghĩa là chất lượng kém hơn vì chưa có số liệu chuẩn hóa theo quy mô dự án; "
               "bảng không xếp hạng dự án. Chọn một dòng để xem việc cần làm và mở đúng các lỗi liên quan.")
    rows = [{"Dự án": display_project_name(p.name), "Lỗi hợp lệ": p.issues,
             "Quá hạn / có hạn xử lý": svc.with_share(p.overdue, p.with_deadline) if p.with_deadline else "chưa có hạn xử lý",
             "Cần xác minh": p.flagged,
             "Chi phí xử lý (M)": (f"{svc.money_short(p.cost_total)} · {p.cost_issues}/{p.issues} lỗi" if p.cost_issues else f"chưa có · 0/{p.issues} lỗi"),
             "Việc cần làm": "; ".join(p.actions)} for p in board.attention]
    event = st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True, on_select="rerun", selection_mode="single-row",
                         key=f"an_{mode}_projects_table",
                         column_config={"Việc cần làm": st.column_config.TextColumn(width="large"), "Dự án": st.column_config.TextColumn(width="medium")})
    picked = event.selection.rows if event and event.selection else []
    chosen = board.attention[picked[0]] if picked and picked[0] < len(board.attention) else None
    if not chosen:
        return
    name = display_project_name(chosen.name)
    with st.container(border=True, key=f"an_{mode}_project_detail"):
        st.subheader(name)
        st.markdown("**Việc cần làm:** " + "; ".join(chosen.actions) + ".")
        st.caption(f"Phân loại: hạng mục (F) có ở {svc.with_share(chosen.with_category, chosen.issues)} lỗi · mảng việc (G) có ở "
                   f"{svc.with_share(chosen.with_work_area, chosen.issues)} lỗi · chi phí xử lý (M) có ở {svc.with_share(chosen.cost_issues, chosen.issues)} lỗi.")
        first, second, third = st.columns(3, gap="small")
        with first:
            link_button(f"Xem {len(chosen.overdue_ids):,} lỗi quá hạn", f"an_{mode}_pd_overdue",
                        svc.ReportLink(chosen.overdue_ids, f"Quá hạn · {name}", (chosen.project_id,)))
        with second:
            link_button(f"Xem {len(chosen.flagged_ids):,} lỗi cần xác minh", f"an_{mode}_pd_flagged",
                        svc.ReportLink(chosen.flagged_ids, f"Cần xác minh · {name}", (chosen.project_id,)))
        with third:
            lazy_link_button(f"Xem tất cả {chosen.issues:,} lỗi", f"an_{mode}_pd_all", session, f, f"Dự án {name}",
                             Issue.project_id == chosen.project_id, project_ids=(chosen.project_id,))


def render_overdue_list(session, board: svc.Dashboard, f: DashFilters, mode: str) -> None:
    if not board.overdue_total:
        st.caption("Không có lỗi có cảnh báo quá hạn để liệt kê.")
        return
    longest, median = repo.overdue_days(session, f)
    rows = repo.overdue_rows(session, f, OVERDUE_ROWS)
    shown = rows[:OVERDUE_SHOWN]
    st.caption(f"Quá hạn lâu nhất: {f'{longest:,} ngày' if longest is not None else '—'} · trung vị: {f'{median:,.0f} ngày' if median is not None else '—'} "
               f"(tính đến {board.today:%d/%m/%Y}). Hạn cũ nhất lên trước.")
    data = pd.DataFrame([{"Dự án": display_project_name(r.project), "Tài liệu": r.filename, "STT": r.stt, "Hạn xử lý": r.deadline,
                          "Quá hạn (ngày)": r.days_late, "Nội dung lỗi": " ".join((r.description or "").split())[:120]} for r in shown])
    data["STT"] = data["STT"].map(lambda value: "—" if pd.isna(value) else str(int(value)))      # a row without STT is shown, not hidden
    event = st.dataframe(data, hide_index=True, use_container_width=True, height=min(330, 38 * (len(shown) + 1)), on_select="rerun",
                         selection_mode="single-row", key=f"an_{mode}_overdue_table",
                         column_config={"Hạn xử lý": st.column_config.DateColumn(format="DD/MM/YYYY"),
                                        "Nội dung lỗi": st.column_config.TextColumn(width="large")})
    picked = event.selection.rows if event and event.selection else []
    chosen = shown[picked[0]] if picked and picked[0] < len(shown) else None
    st.caption(f"Hiển thị {len(shown)} trong {board.overdue_total:,} lỗi.")
    first, second, _ = st.columns([1.1, 1.1, 1.4], gap="small")
    if first.button("Mở lỗi đã chọn ở Duyệt dữ liệu", key=f"an_{mode}_overdue_open", icon=":material/fact_check:", disabled=chosen is None,
                    use_container_width=True, help=None if chosen else "Chọn một dòng trong bảng trước."):
        open_in_review(chosen)
    with second:
        link_button(f"Xem {board.overdue_total:,} lỗi quá hạn trong Báo cáo", f"an_{mode}_overdue_report",
                    svc.ReportLink(board.kpis["overdue"].issue_ids, "Mọi lỗi có cảnh báo quá hạn"))
    if board.implausible_deadlines:
        note(f"{board.implausible_deadlines:,} lỗi có hạn xử lý ngoài năm 2000–2100 vẫn bị tính theo quy tắc trên; nên đối chiếu với PDF.", warn=True)


def render_method(board: svc.Dashboard) -> None:
    """What the figures mean and what they cannot say. No processing steps, no logs: those stay in the background."""
    n = board.scope.valid
    r = board.readiness
    st.markdown(f"**Phạm vi:** {n:,} lỗi BU đã xác nhận, thuộc tài liệu đã xử lý xong, có dự án và mô tả. Lỗi chờ duyệt, đã từ chối hoặc là bản cũ của một dòng "
                f"được upload lại không được tính. Gợi ý AI mà BU chưa nhận không nằm trong dữ liệu. Cập nhật {board.computed_at.astimezone():%d/%m/%Y %H:%M}, "
                f"tính đến ngày {board.today:%d/%m/%Y}.")
    st.markdown(
        "- **Quá hạn (cột L):** hạn xử lý (K) trước hôm nay và Kết quả xử lý (N) trống; mẫu số là lỗi có K. Nếu BU điều chỉnh L (có lý do, người sửa, thời điểm), "
        "con số dùng giá trị đã điều chỉnh. 'Có cảnh báo quá hạn' không có nghĩa 'chắc chắn chưa khắc phục'.\n"
        "- **Chi phí:** cộng cột M hoặc P của các lỗi có giá trị; 0 là giá trị đã ghi, ô trống là chưa có thông tin, giá trị âm bị loại; không ước tính; "
        "số tiền chỉ nhắc trong mô tả không được tính. M và P là hai khoản khác nhau nên không cộng với nhau.\n"
        "- **Cơ cấu F/G:** hai cột phân loại riêng. Tỷ lệ = số lỗi của giá trị / số lỗi đã phân loại ở cột đó. G đọc từ PDF cũ chưa được BU sửa không được tính.\n"
        "- **Theo tháng:** theo ngày ghi nhận của lỗi, chỉ các tháng có dữ liệu; đây là phân bố, chưa phải xu hướng.\n"
        "- **Điều cần lưu ý:** quy tắc cố định trên số đếm của cơ sở dữ liệu, không dùng AI; thứ tự là thứ tự đọc, không phải mức độ nghiêm trọng của lỗi nghiệm thu.")
    st.markdown("**Đủ căn cứ để nói:** " + "; ".join(r.can_conclude) + ".")
    st.markdown("**Chưa thể kết luận:** " + ("; ".join(r.cannot_conclude) + "." if r.cannot_conclude else "không có kết luận nào bị chặn bởi các quy tắc đã kiểm tra."))
    notes = []
    if board.future_record_dates:
        notes.append(f"{board.future_record_dates:,} lỗi có ngày ghi nhận sau hôm nay (vẫn được đếm)")
    if board.costs.m_invalid or board.costs.p_invalid:
        notes.append(f"{board.costs.m_invalid + board.costs.p_invalid:,} giá trị chi phí âm bị loại khỏi tổng")
    if notes:
        st.markdown("**Cần đối chiếu:** " + "; ".join(notes) + ".")
    st.caption("Chưa có so sánh với kỳ trước, chức năng chốt báo cáo hay gửi yêu cầu bổ sung về BU. Bảng chi tiết A–T và file Excel ở trang Báo cáo. " + r.note)


def render_details(session, board: svc.Dashboard, f: DashFilters, mode: str) -> None:
    with st.expander("Chi tiết theo dự án"):
        render_projects(session, board, f, mode)
    with st.expander("Lỗi quá hạn cần theo dõi"):
        render_overdue_list(session, board, f, mode)
    with st.expander("Căn cứ số liệu và giới hạn"):
        render_method(board)


# ------------------------------------------------------------------ page
def render_analytics() -> None:
    page_heading("Phân tích dữ liệu", "Tổng hợp và phân tích dữ liệu lỗi, chi phí và tiến độ xử lý theo dự án và thời gian.")
    mode, sessions = choose_mode()
    if mode == DEMO:
        demo_banner()
    upload_dir = None
    if mode == REAL:
        try:
            upload_dir = Settings.load().upload_dir
        except ConfigurationError:
            upload_dir = None
    try:
        with sessions() as session:
            f, chips = filter_bar(session, mode)
            board = svc.build(session, f, upload_dir)
            render_scope(board, chips)
            if not board.scope.valid:
                empty_state("Chưa có lỗi đã xác nhận hợp lệ trong phạm vi này",
                            "Dashboard chỉ dùng lỗi BU đã xác nhận. Hãy nới bộ lọc, hoặc xác nhận thêm lỗi ở Duyệt dữ liệu.")
                return
            render_kpis(board)
            with st.container(key="an_row_main"):
                left, right = st.columns([1.65, 1], gap="small")
                with left:
                    render_project_months(session, board, f, mode)
                with right:
                    render_overdue_ring(board, mode)
            with st.container(key="an_row_cost"):
                left, right = st.columns(2, gap="small")
                with left:
                    render_costs(board, mode)
                with right:
                    render_structure(board, mode)
            render_attention(board, mode)
            render_details(session, board, f, mode)
    except SQLAlchemyError:
        if mode == DEMO:
            st.error("Cơ sở dữ liệu Demo chưa sẵn sàng. Chạy `python -m scripts.seed_analytics_demo` rồi tải lại trang.")
        else:
            st.error("Không đọc được dữ liệu phân tích. Kiểm tra PostgreSQL và migration rồi tải lại trang.")
