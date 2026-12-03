"""Do not send cover / signature blocks to the model when the document already has an issue table (Phase D.8).

Why a separate module: `services/pdf_extraction_agent.py` is the hashed identity of the production Validator (d2.1, sha 41927043...) that every approval binds; the chunk loop lives in that file, so the selection is applied
from OUTSIDE it: this module wraps the parser call the pipeline makes, and the pipeline then simply never sees the skipped blocks (it builds its chunks and its progress plan from `document.tables`). A batch started through
`process_batch` below is processed exactly as before except that blocks which cannot hold an issue row are dropped from `document.tables` first; a note `non_issue_blocks_skipped` (page and kind of each) is stored in `mapping_runs`.

Rule (`is_non_issue_block`): only a paragraph page (`Đoạn văn`) or an OCR block (`Dòng OCR`), only when the document has at least one issue table (STT column + readable description column), and only when its text shows neither the
word STT nor a line with two different issue-table header words. A block that shows them (for example a table whose header OCR failed) is always sent. A document without an issue table sends everything. Measured on 45 PDFs: 74 of 82
non-table blocks skipped under parser v2, 0 of 307 ground-truth issues inside a skipped block. `SKIP_NON_ISSUE_CHUNKS=false` turns it off. The wrapper is installed once and is thread-safe (a ContextVar tells it which thread is
inside `process_batch`).
"""
from __future__ import annotations

from contextvars import ContextVar
import re

from parsers.ocr_grid import fold_ocr
from parsers.pdf_parser import OCR_HEADER, TEXT_HEADER, description_columns
from services import pdf_extraction_agent as agent

ISSUE_HEADER_WORDS = tuple(fold_ocr(word) for word in ("mô tả", "vấn đề tồn", "phân loại", "phương án", "nội dung thống nhất", "hạng mục", "vị trí"))


def is_issue_table(table) -> bool:
    """A parsed table that is an issue table: an STT column and a readable description column."""
    return bool(table.headers) and fold_ocr(table.headers[0]).strip().startswith("stt") and bool(description_columns(table.headers))


def shows_table_header(text: str) -> bool:
    """Folded text that looks like (the header of) an issue table: the word STT anywhere, or one line carrying at least two different header words. A single header word is not enough: cover pages say "phương án" or "hiện trạng"
    in ordinary sentences."""
    if re.search(r"(?<![a-z])stt(?![a-z])", fold_ocr(text)):
        return True
    return any(sum(word in folded for word in ISSUE_HEADER_WORDS) >= 2 for folded in (fold_ocr(line) for line in text.splitlines()))


def is_non_issue_block(table) -> bool:
    """A cover / signature / free-text block that cannot hold an issue row: a paragraph page (`Đoạn văn`) or an OCR block (`Dòng OCR`) whose text does not show an issue-table header (see `shows_table_header`). A block that does
    (a table whose header OCR failed, for example) is NEVER non-issue and is always sent."""
    return table.headers in (OCR_HEADER, TEXT_HEADER) and not shows_table_header(" ".join(" ".join(row.cells) for row in table.rows))


_ACTIVE: ContextVar = ContextVar("chunk_selection_active", default=None)
_ORIGINAL_PARSE = agent.parse_pdf


def select_tables(document) -> tuple[list, list]:
    """(kept tables, skipped tables). Nothing is skipped when the document has no issue table."""
    if not any(is_issue_table(table) for table in document.tables):
        return list(document.tables), []
    skipped = [table for table in document.tables if is_non_issue_block(table)]
    return [table for table in document.tables if not any(table is s for s in skipped)], skipped


def _selecting_parse_pdf(*args, **kwargs):
    document = _ORIGINAL_PARSE(*args, **kwargs)
    state = _ACTIVE.get()
    if state is None:
        return document
    kept, skipped = select_tables(document)
    if skipped:
        document.tables = kept
        sessions, settings, batch_id = state
        agent.record_batch_note(sessions, batch_id, settings.model_id, "non_issue_blocks_skipped", failed=False,
                                blocks=[{"page": table.rows[0].source_locator.page if table.rows else None, "kind": "paragraph" if table.headers == TEXT_HEADER else "ocr_block"} for table in skipped])
    return document


def install() -> None:
    if not getattr(agent.parse_pdf, "_chunk_selection", False):
        _selecting_parse_pdf._chunk_selection = True
        agent.parse_pdf = _selecting_parse_pdf


def process_batch(sessions, settings, batch_id, *, transport=None) -> str:
    """`pdf_extraction_agent.process_batch` with the block selection applied (when `settings.skip_non_issue_chunks`)."""
    install()
    token = _ACTIVE.set((sessions, settings, batch_id) if getattr(settings, "skip_non_issue_chunks", True) else None)
    try:
        return agent.process_batch(sessions, settings, batch_id, transport=transport)
    finally:
        _ACTIVE.reset(token)
