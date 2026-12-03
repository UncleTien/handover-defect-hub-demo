"""Render the selected source page independently of browser zoom."""

from base64 import b64encode
from html import escape
from io import BytesIO
from math import isfinite
from pathlib import Path

import pdfplumber
import streamlit as st
import streamlit.components.v1 as components
from pdfminer.pdftypes import PDFException

from parsers.pdf_parser import parse_pdf
from services.source_geometry import alnum, attach_geometry, locator_from_rows
from services.upload_service import UploadError, resolve_upload


def set_viewer(**changes) -> None:
    st.session_state.review_viewer.update(changes)


UNAVAILABLE_REASONS = {
    "missing": "Không tìm thấy tệp PDF gốc của “{name}” trên máy chủ.",
    "unreadable": "Tệp PDF gốc của “{name}” bị hỏng hoặc không đọc được.",
    "invalid": "Đường dẫn tệp PDF gốc của “{name}” không hợp lệ.",
}


def pdf_unavailable_reason(root: Path, relative: str) -> tuple[Path | None, str | None]:
    """Return (path, None) for a readable source file, else (None, reason key)."""
    try:
        path = resolve_upload(root, relative)
    except UploadError:
        return None, "invalid"
    return (path, None) if path.is_file() else (None, "missing")


def render_pdf_unavailable(batch, reason: str) -> None:
    """Keep the PDF pane at full height and say why this issue has no source page."""
    st.session_state.review_viewer["unavailable"] = reason
    message = UNAVAILABLE_REASONS[reason].format(name=escape(batch.original_filename))
    st.html(
        '<div class="handover-pdf-empty" role="status"><strong>Chưa xem được PDF nguồn</strong>'
        f'<p>{message}</p>'
        '<p>Thông tin A–T của lỗi vẫn xem được ở bên phải. Nếu cần đối chiếu nguồn, hãy tải lại '
        'tài liệu này ở trang Tải PDF.</p></div>'
    )


def source_highlight(locator: dict, page: int, page_width: float,
                     page_height: float) -> tuple[float, float, float, float] | None:
    """Return a verified source bbox as page-relative percentages."""
    if page not in {locator.get("page"), locator.get("page_end")} or page_width <= 0 or page_height <= 0:
        return None
    bbox = locator.get("bbox") if locator.get("page") == page else locator.get("page_end_bbox")
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        x0, top, x1, bottom = map(float, bbox)
    except (TypeError, ValueError):
        return None
    if not all(map(isfinite, (x0, top, x1, bottom))):
        return None
    if x0 < 0 or top < 0 or x1 > page_width or bottom > page_height or x1 <= x0 or bottom <= top:
        return None
    return (x0 / page_width * 100, top / page_height * 100,
            (x1 - x0) / page_width * 100, (bottom - top) / page_height * 100)


def source_locator_with_parsed_bbox(locator: dict, parsed_rows: list[dict],
                                    description: str | None) -> dict:
    return locator_from_rows(locator, parsed_rows, description)


@st.cache_data(show_spinner=False)
def parsed_source_rows(path: str, original_filename: str, modified_ns: int) -> list[dict]:
    """Cache source geometry from the original PDF for legacy batches without bbox."""
    document = parse_pdf(Path(path), original_filename)
    return [
        {
            "page": row.source_locator.page,
            "row_index": row.source_locator.row_index,
            "source_stt": row.source_locator.source_stt,
            "bbox": row.source_locator.bbox,
            "page_end": row.source_locator.page_end,
            "page_end_bbox": row.source_locator.page_end_bbox,
            "cells": [alnum(cell) for cell in row.cells],
        }
        for table in document.tables for row in table.rows
    ]


def build_pdf_page_html(*, image_base64: str, mode: str, zoom: int, page: int,
                        total: int, natural_width: int,
                        highlight: tuple[float, float, float, float] | None,
                        badge: str = "") -> str:
    """Build the isolated page canvas so image and highlight share one coordinate system."""
    initial_width = "100%" if mode != "zoom" else f"{zoom}%"
    overlay = ""
    scroll_script = ""
    if highlight:
        left, top, width, height = highlight
        overlay = (
            '<div class="source-highlight" id="source-highlight" '
            f'style="left:{left:.6f}%;top:{top:.6f}%;width:{width:.6f}%;'
            f'height:{height:.6f}%" aria-label="Vùng nguồn của lỗi đang chọn"></div>'
        )
        scroll_script = (
            "requestAnimationFrame(() => {const h=document.getElementById('source-highlight'),"
            "v=document.getElementById('viewer'),a=h.getBoundingClientRect(),b=v.getBoundingClientRect();"
            "v.scrollTop+=a.top-b.top-(v.clientHeight-a.height)/2;"
            "v.scrollLeft+=a.left-b.left-(v.clientWidth-a.width)/2;});"
        )
    tone = " missing" if highlight is None and badge.startswith("Chưa") else ""
    badge_html = f'<div class="badge{tone}" id="badge">{escape(badge)}</div>' if badge else ""
    return f"""<!doctype html>
<html lang="vi"><head><meta charset="utf-8"><style>
*{{box-sizing:border-box}} html,body{{height:100%;margin:0;background:#e9eef2}}
body{{font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#152435}}
.viewer{{position:relative;height:100%;overflow:auto;padding:10px;overscroll-behavior:contain}}
.page{{position:relative;width:{initial_width};margin:auto;background:#fff;box-shadow:0 3px 14px #15243520}}
.page img{{display:block;width:100%;height:auto;user-select:none}}
.source-highlight{{position:absolute;border:3px solid #078554;background:#d9f99d42;
  box-shadow:0 0 0 2px #fff9,0 2px 10px #064e3b55;pointer-events:none}}
.badge{{position:fixed;z-index:3;left:50%;bottom:14px;transform:translateX(-50%);max-width:90%;
  background:#fff;color:#075f42;border:1px solid #bfe5d6;border-radius:20px;padding:7px 16px;
  font-size:13px;font-weight:700;box-shadow:0 3px 14px #064e3b2e;white-space:nowrap}}
.badge.missing{{color:#8a5a00;border-color:#efd9a2;background:#fffaf0}}
.fullscreen{{position:fixed;z-index:4;right:20px;top:18px;border:1px solid #b8c8d2;
  border-radius:8px;background:#fff;color:#15303b;padding:8px 12px;font-weight:650;cursor:pointer;
  box-shadow:0 2px 8px #15243522}}
.fullscreen:hover{{background:#edf7f3;border-color:#078554}}
.fullscreen:focus-visible{{outline:3px solid #70cda9;outline-offset:2px}}
</style></head><body>
{badge_html}<button class="fullscreen" id="fullscreen" type="button" aria-label="Mở PDF toàn màn hình">Toàn màn hình</button>
<div class="viewer" id="viewer" tabindex="0" aria-label="Trang PDF {page} trên {total}">
  <div class="page" id="page"><img id="pdf-image" src="data:image/png;base64,{image_base64}"
       alt="Trang {page} của PDF nguồn">{overlay}</div>
</div>
<script>
const viewer=document.getElementById('viewer'), shell=document.getElementById('page'), image=document.getElementById('pdf-image');
function fitPage(){{
  if ('{mode}' === 'zoom') {{
    shell.style.width=Math.max(1,Math.floor((viewer.clientWidth-20)*{zoom}/100))+'px';
    return;
  }}
  if ('{mode}' !== 'page' || !image.naturalWidth) return;
  const scale=Math.min((viewer.clientWidth-20)/image.naturalWidth,(viewer.clientHeight-20)/image.naturalHeight);
  shell.style.width=Math.max(1,Math.floor(image.naturalWidth*scale))+'px';
}}
image.addEventListener('load',()=>{{fitPage();{scroll_script}}});
window.addEventListener('resize',fitPage);
document.getElementById('fullscreen').addEventListener('click',async()=>{{
  if (!document.fullscreenElement) await document.documentElement.requestFullscreen();
  else await document.exitFullscreen();
}});
</script></body></html>"""


def render_pdf_viewer(issue, batch, settings) -> None:
    viewer = st.session_state.setdefault("review_viewer", {
        "open": True, "page": 1, "zoom": 100, "mode": "width",
    })
    locator = dict(issue.source_locator or {})
    source_page = locator.get("page")
    if viewer.get("issue") != issue.id or viewer.get("batch") != batch.id:
        new_document = viewer.get("batch") != batch.id
        viewer.update(issue=issue.id, batch=batch.id)
        if type(source_page) is int and source_page > 0:
            viewer["page"] = source_page
        elif new_document:
            viewer["page"] = 1

    st.html(f'<div class="handover-pdf-title"><span>PDF gốc: {escape(batch.original_filename)}</span>'
            '<span class="handover-pdf-title-actions">Đối chiếu biên bản</span></div>')
    if not viewer["open"]:
        st.button("Mở PDF", icon=":material/picture_as_pdf:", on_click=set_viewer,
                  kwargs={"open": True})
        return
    path, reason = pdf_unavailable_reason(settings.upload_dir, batch.storage_path)
    if reason:
        render_pdf_unavailable(batch, reason)
        return
    viewer["unavailable"] = None
    try:
        if not locator.get("bbox"):
            # Text-layer rows are cheap to locate; OCR re-parsing is only the fallback for scans.
            locator = attach_geometry(path, locator, issue.mo_ta_van_de)
            if not locator.get("bbox"):
                with st.spinner("Đang xác định vị trí nguồn từ PDF gốc…"):
                    locator = source_locator_with_parsed_bbox(
                        locator,
                        parsed_source_rows(str(path), batch.original_filename, path.stat().st_mtime_ns),
                        issue.mo_ta_van_de,
                    )
        with pdfplumber.open(path) as pdf:
            total = len(pdf.pages)
            if not total:
                st.warning("PDF không có trang để hiển thị.")
                return
            page = viewer["page"] = min(max(viewer["page"], 1), total)
            previous, number, following, zoom_out, zoom_label, zoom_in, fit, actions = st.columns(
                [.4, 1.25, .4, .4, .75, .4, .45, .45], vertical_alignment="center")
            previous.button(":material/chevron_left:", help="Trang PDF trước",
                            disabled=page == 1, on_click=set_viewer, kwargs={"page": page - 1},
                            key="review_pdf_prev", use_container_width=True)
            widget_key = "review_pdf_page_input"
            st.session_state[widget_key] = page
            number.html(f"<div class='handover-pdf-page-count'>Trang <strong>{page}</strong>"
                        f"<span>/ {total}</span></div>")
            following.button(":material/chevron_right:", help="Trang PDF sau",
                             disabled=page == total, on_click=set_viewer, kwargs={"page": page + 1},
                             key="review_pdf_next", use_container_width=True)
            zoom = viewer["zoom"] if viewer["mode"] == "zoom" else 100
            zoom_out.button(":material/remove:", help="Thu nhỏ", key="review_zoom_out",
                            disabled=zoom <= 50, use_container_width=True,
                            on_click=set_viewer, kwargs={"mode": "zoom", "zoom": zoom - 25})
            zoom_label.html(f"<div class='handover-pdf-page-count'><strong>{zoom}%</strong></div>")
            zoom_in.button(":material/add:", help="Phóng to", key="review_zoom_in",
                           disabled=zoom >= 250, use_container_width=True,
                           on_click=set_viewer, kwargs={"mode": "zoom", "zoom": zoom + 25})
            fit.button(":material/fit_width:", help="Vừa chiều rộng", key="review_fit_width",
                       type="primary" if viewer["mode"] == "width" else "secondary",
                       use_container_width=True, on_click=set_viewer, kwargs={"mode": "width"})
            with actions.popover("", icon=":material/more_horiz:", use_container_width=True):
                st.button("Vừa trang", on_click=set_viewer, kwargs={"mode": "page"})
                st.number_input("Đi tới trang", 1, total, key=widget_key,
                                on_change=lambda: set_viewer(page=st.session_state[widget_key]))
                st.download_button("Tải PDF gốc", path.read_bytes(), batch.original_filename,
                                   "application/pdf", key="review_source_download")
                st.caption("Dùng nút Toàn màn hình ngay trên trang PDF để mở rộng vùng đọc.")
                st.button("Đóng PDF", on_click=set_viewer, kwargs={"open": False})

            pdf_page = pdf.pages[page - 1]
            # A single cached page per session keeps repeated zoom actions inexpensive.
            dpi = min(240, max(120, int((40_000_000_000 / (pdf_page.width * pdf_page.height)) ** 0.5)))
            cache_key = (batch.id, str(path), path.stat().st_mtime_ns, page)
            cached = st.session_state.get("review_preview")
            if not cached or cached[0] != cache_key:
                with st.spinner("Đang mở trang PDF…"):
                    with pdf_page.to_image(resolution=dpi).original as image, BytesIO() as buffer:
                        image.save(buffer, format="PNG")
                        cached = (cache_key, b64encode(buffer.getvalue()).decode("ascii"))
                        st.session_state.review_preview = cached
            highlight = source_highlight(locator, page, pdf_page.width, pdf_page.height)
            source_label = locator.get("source_stt") or issue.stt or "—"
            if highlight:
                badge = f"Đang xem: STT {source_label}"
                if locator.get("page_end") and page == locator.get("page"):
                    badge += f" · tiếp tục sang trang {locator['page_end']}"
            elif page in {source_page, locator.get("page_end")}:
                badge = "Chưa xác định vị trí nguồn"
            else:
                badge = f"Trang nguồn của STT {source_label}: {source_page}" if source_page else ""
            components.html(build_pdf_page_html(
                image_base64=cached[1], mode=viewer["mode"], zoom=viewer["zoom"],
                page=page, total=total, natural_width=round(pdf_page.width * dpi / 72),
                highlight=highlight, badge=badge,
            ), height=690, scrolling=False)
    except (OSError, UploadError, PDFException, ValueError, RuntimeError):
        render_pdf_unavailable(batch, "unreadable")
