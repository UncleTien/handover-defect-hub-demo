"""Locate an issue's source row on its PDF page without changing the parser.

The parser records a row bbox only for OCR grids and merged cells, so ordinary rows of a
text-layer PDF reach the database without geometry. This module recovers that geometry from
pdfplumber's table rows by matching the stored issue text, and refuses weak or ambiguous
matches: a missing highlight is acceptable, a wrong one is not.
"""

import re
from collections.abc import Iterable
from difflib import SequenceMatcher
from pathlib import Path

import pdfplumber
from pdfminer.pdftypes import PDFException

from services.search_text import search_text

MIN_MATCH_CHARS = 12
MIN_COVERAGE = 0.88  # share of the issue text found in order inside one source cell
MIN_MARGIN = 0.12    # best row must beat every other row by this much


def alnum(value: object) -> str:
    """Compare text without punctuation, arrows or spacing that OCR and the LLM may change."""
    return re.sub(r"[\W_]+", "", search_text(value))


def coverage(needle: str, cell: str) -> float:
    if needle in cell:
        return 1.0
    blocks = SequenceMatcher(None, needle, cell, autojunk=False).get_matching_blocks()
    return sum(block.size for block in blocks) / len(needle)


def pick_row(rows: Iterable[dict], description: str | None, source_stt: str | None = None) -> dict | None:
    """Return the single row whose cells contain the description, or None when unsure."""
    needle = alnum(description or "")
    if len(needle) < MIN_MATCH_CHARS:
        return None
    scored = sorted(
        ((max((coverage(needle, cell) for cell in row.get("cells", ()) if cell), default=0.0), index, row)
         for index, row in enumerate(rows) if row.get("bbox")),
        key=lambda item: (-item[0], item[1]),
    )
    if not scored or scored[0][0] < MIN_COVERAGE:
        return None
    if len(scored) == 1 or scored[0][0] - scored[1][0] >= MIN_MARGIN:
        return scored[0][2]
    # Equal text in several rows (repeated defects): the printed row number may break the tie.
    wanted = alnum(source_stt or "")
    tied = [row for score, _, row in scored
            if score >= scored[0][0] - 1e-9 and wanted and row.get("cells") and row["cells"][0] == wanted]
    return tied[0] if len(tied) == 1 else None


def text_rows(path: Path, page_number: int) -> list[dict]:
    """Rows of every table with a text layer on one page, with bbox in PDF points."""
    try:
        with pdfplumber.open(path) as pdf:
            if not 1 <= page_number <= len(pdf.pages):
                return []
            result = []
            for table in pdf.pages[page_number - 1].find_tables():
                for row, cells in zip(table.rows, table.extract()):
                    if any(cell and cell.strip() for cell in cells):
                        result.append({
                            "page": page_number, "bbox": tuple(row.bbox),
                            "cells": [alnum(cell or "") for cell in cells],
                        })
            return result
    except (PDFException, OSError, ValueError):
        return []


def attach_geometry(path: Path, locator: dict, description: str | None,
                    cache: dict[int, list[dict]] | None = None) -> dict:
    """Return the locator with bbox / page_end_bbox filled in when the text layer proves them.

    `cache` (page number -> rows) is owned by the caller so one batch parses each page once.
    """
    if locator.get("bbox") or not description or not isinstance(locator.get("page"), int):
        return locator
    cache = {} if cache is None else cache

    def rows_of(page: int) -> list[dict]:
        if page not in cache:
            cache[page] = text_rows(path, page)
        return cache[page]

    row = pick_row(rows_of(locator["page"]), description, locator.get("source_stt"))
    if row is None:
        return locator
    result = {**locator, "bbox": list(row["bbox"])}
    end = locator.get("page_end")
    if isinstance(end, int) and end != locator["page"] and not locator.get("page_end_bbox"):
        continuation = pick_row(rows_of(end), description, locator.get("source_stt"))
        if continuation is not None:
            result["page_end_bbox"] = list(continuation["bbox"])
    return result


def locator_from_rows(locator: dict, rows: list[dict], description: str | None) -> dict:
    """Fill a missing bbox from already-parsed rows (e.g. OCR output) when the text clearly matches one.

    Legacy batches stored row_index 0 for every issue, so position indexes cannot identify a
    row; the issue text can. Weak or ambiguous matches leave the locator untouched.
    """
    if locator.get("bbox") or not description:
        return locator
    pages = {locator.get("page"), locator.get("page_end")} - {None}
    best = pick_row([row for row in rows if row.get("page") in pages], description,
                    locator.get("source_stt"))
    if best is None:
        return locator
    result = dict(locator)
    for key in ("source_stt", "bbox", "page_end", "page_end_bbox"):
        if best.get(key) is not None:
            result[key] = best[key]
    # A recovered row may start on another page than the legacy locator recorded.
    result["page"] = best["page"]
    return result
