"""Data-quality panel of the Review screen (Phase 2). The per-document summary was removed from the batches page.

Everything here is computed by `services/quality_service.py`; this file only draws it. The panel is
read-only: it never edits A–T, the review status or the I/J repeat-warning columns.
"""
from html import escape

import streamlit as st

from services.export_headers import EXPORT_HEADERS
from services.quality_service import DIMENSIONS, QualityReport

LETTER_LABELS = {chr(ord("A") + index): label.split(" (")[0] for index, label in enumerate(EXPORT_HEADERS)}


def field_names(letters) -> str:
    return ", ".join(f"{letter} ({LETTER_LABELS[letter]})" for letter in letters if letter in LETTER_LABELS)


def render_quality(report: QualityReport) -> None:
    """Status chip plus one line per finding; the good case stays a single line to save space."""
    if not report.findings:
        st.html(f'<div class="handover-quality handover-q-{report.status}"><span class="handover-q-chip">{report.label}</span>'
                '<span class="handover-q-note">Kiểm tra chất lượng tự động không phát hiện cảnh báo.</span></div>')
        return
    items = "".join(
        f'<li><b>{escape(DIMENSIONS[finding.dimension])}</b> · {escape(finding.message)}'
        + (f'<small> Trường: {escape(field_names(finding.fields))}</small>' if finding.fields else "") + "</li>"
        for finding in report.findings
    )
    kinds = ", ".join(dict.fromkeys(DIMENSIONS[finding.dimension] for finding in report.findings))
    # Collapsed by default so the form below stays in reach; the coloured chip and the criteria are always visible.
    st.html(
        f'<details class="handover-quality handover-q-{report.status}"><summary>'
        f'<span class="handover-q-chip">{report.label}</span>'
        f'<span class="handover-q-title">Chất lượng dữ liệu · {len(report.findings)} cảnh báo</span>'
        f'<span class="handover-q-kinds">{escape(kinds)}</span></summary>'
        f'<ul>{items}</ul><p class="handover-q-note">Quy tắc tự động từ dữ liệu đã lưu, chỉ để tham khảo. '
        'Cột có dấu ⚠ trong form nằm trong các cảnh báo. Không sửa dữ liệu A–T và không đổi cột I/J.</p></details>'
    )
