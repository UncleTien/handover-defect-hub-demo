from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
import logging
import re
import unicodedata
from pathlib import Path
from time import monotonic

import pdfplumber
import pytesseract
from PIL import Image
from pdfminer.pdftypes import PDFException
from pytesseract import Output

from parsers import options as parser_options
from parsers.ocr_grid import (
    OCR_CLASSIFICATIONS, RENDER_DPI, SOURCE_NUMBER, classification_key, detect_continuation_grid, detect_grid, fold_ocr, ocr_grid, ocr_scale, one_substitution, recognize_cell,
)

LOGGER = logging.getLogger(__name__)
PARSER_VERSION = "pdf-parser-v8"
OCR_HEADER = ["Dòng OCR"]
TEXT_HEADER = ["Đoạn văn"]


class PdfParseError(ValueError):
    pass


@dataclass(frozen=True)
class SourceLocator:
    file: str
    page: int
    table_index: int
    row_index: int
    page_end: int | None = None
    source_stt: str | None = None
    bbox: tuple[float, float, float, float] | None = None
    page_end_bbox: tuple[float, float, float, float] | None = None
    ocr_raw_classification: str | None = None
    # E1 STT recovery (off; only set on a row whose STT was inferred; the raw reading stays in cells[0]). None means "not set" so legacy output gets no extra keys.
    raw_stt: str | None = None
    inferred_stt: str | None = None
    inference_reason: str | None = None
    requires_bu_review: bool | None = None


@dataclass(frozen=True)
class ExtractedRow:
    cells: list[str]
    source_locator: SourceLocator
    group: str = ""
    group_heading: bool = False
    spanning_title: bool = False
    scan_grid: bool = False
    ocr_supplemented: bool = False  # bbox is an OCR image cell, not a digital table row


@dataclass
class ExtractedTable:
    headers: list[str]
    rows: list[ExtractedRow] = field(default_factory=list)
    column_starts: tuple[float, ...] = ()
    open_bottom: bool = False


@dataclass
class ParsedDocument:
    tables: list[ExtractedTable]
    raw_text: str
    page_count: int
    failed_pages: tuple[int, ...]
    page_results: list[dict] = field(default_factory=list)


def ocr_rows(page: pdfplumber.page.Page, language: str, resolution: int = 300) -> list[list[str]]:
    with page.to_image(resolution=resolution).original as image:
        data = pytesseract.image_to_data(
            image, lang=language, output_type=Output.DICT, timeout=45,
        )
    words = sorted(
        (data["top"][i] + data["height"][i] // 2, data["left"][i],
         data["width"][i], data["height"][i], word)
        for i, word in enumerate(data["text"]) if word.strip()
    )
    lines = []
    for word in words:
        if not lines or abs(word[0] - lines[-1][0][0]) > max(5, word[3] // 2):
            lines.append([])
        lines[-1].append(word)
    result = []
    for line in lines:
        cells = []
        right = 0
        for _, left, width, height, word in sorted(line, key=lambda item: item[1]):
            if cells and left - right <= height * 2:
                cells[-1] += " " + word
            else:
                cells.append(word)
            right = left + width
        result.append(cells)
    return result


def locate_ocr_header(lines: list[list[str]]) -> int | None:
    for index, row in enumerate(lines[:-1]):
        if len(row) < 2:
            continue
        if row[0].casefold() == "stt":
            return index
        words = " ".join(row[1:]).casefold()
        ascii_words = "".join(
            char for char in unicodedata.normalize("NFD", words)
            if not unicodedata.combining(char)
        )
        if "mo ta van de" in ascii_words and SOURCE_NUMBER.fullmatch(lines[index + 1][0]):
            row[0] = "STT"
            return index
    return None


def extract_text_table(table: pdfplumber.table.Table) -> list[list[str | None]]:
    matrix = table.extract()
    for index, row in enumerate(table.rows):
        for column, cell in enumerate(row.cells):
            if cell is not None:
                continue
            if column >= len(table.columns):
                continue
            x = table.columns[column].bbox[0]
            for previous in range(index - 1, -1, -1):
                above_cells = table.rows[previous].cells
                above = above_cells[column] if column < len(above_cells) else None
                if above and abs(above[0] - x) < 1 and above[3] >= row.bbox[3] - 1:
                    matrix[index][column] = matrix[previous][column]
                    break
    return matrix


def normalized_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split())


def header_key(value: str) -> str:
    return normalized_text(value).casefold()


def number_columns(headers: list[str]) -> list[int]:
    indices = [index for index, title in enumerate(headers)
               if re.fullmatch(r"stt(?:\s+(?:cấp\s*)?\d+)?", header_key(title))]
    # A merged STT header can span several adjacent cells.
    while indices and indices[-1] + 1 < len(headers) and not headers[indices[-1] + 1].strip():
        indices.append(indices[-1] + 1)
    return indices


def source_number(cells: list[str], columns: list[int]) -> str | None:
    parts = [cells[i].strip().rstrip(".") for i in columns if i < len(cells)
             and SOURCE_NUMBER.fullmatch(cells[i].strip())]
    return ".".join(parts) or None


PLAIN_STT = re.compile(r"[0-9]+\.?")


def stt_state(text: str) -> tuple[str, int | None]:
    """blank | valid (a plain whole number, optional trailing dot) | hierarchical (2.1: never touched) | invalid."""
    text = text.strip()
    if not text:
        return "blank", None
    if PLAIN_STT.fullmatch(text):
        return "valid", int(text.rstrip("."))
    if SOURCE_NUMBER.fullmatch(text):
        return "hierarchical", None
    return "invalid", None


def recover_stt(rows: list[ExtractedRow], lookahead: list[ExtractedRow], headers: list[str]) -> int:
    """E1 (off by default; reachable only through ParserOptions(stt_recovery=True)): infer the STT of a row only when the evidence is complete. Returns the number inferred.

    A row is a candidate when its STT cell is not a plain whole number ("invalid") or repeats the number of another row of the same table ("duplicate"). It receives
    prev + 1 only if (1) the nearest non-blank row on each side holds a plain number that no other row repeats, (2) the two neighbours differ by exactly 2, and
    (3) prev + 1 is not the number of another row nor inferred for another row. Blank cells (page-break fragments), hierarchical numbers (2.1) and tables with more than
    one STT column are never candidates. No ground truth is used. `rows` (table rows) may be replaced; `lookahead` rows (the next page) are only read.
    The raw reading stays in `cells[0]` and in `raw_stt`; `inferred_stt`, `inference_reason` and `requires_bu_review` are stored beside it.
    """
    columns = number_columns(headers)
    if len(columns) != 1:
        return 0
    column = columns[0]
    sequence = rows + lookahead
    states = [stt_state(r.cells[column] if column < len(r.cells) else "") for r in sequence]
    counts = Counter(value for state, value in states if state == "valid")
    unique = {i: value for i, (state, value) in enumerate(states) if state == "valid" and counts[value] == 1}
    plan: dict[int, int] = {}
    for i, row in enumerate(rows):
        state, value = states[i]
        duplicate = state == "valid" and counts[value] > 1
        if row.source_locator.inferred_stt is not None or not (state == "invalid" or duplicate):
            continue
        before = next((j for j in range(i - 1, -1, -1) if states[j][0] != "blank"), None)
        after = next((j for j in range(i + 1, len(sequence)) if states[j][0] != "blank"), None)
        if before in unique and after in unique and unique[after] - unique[before] == 2:
            plan[i] = unique[before] + 1
    taken = set(unique.values())
    inferred_counts = Counter(plan.values())
    done = 0
    for i, number in plan.items():
        if number in taken or inferred_counts[number] > 1:
            continue
        row = rows[i]
        raw = row.cells[column].strip()
        changed = states[i][0] != "valid" or states[i][1] != number
        reason = (("invalid_stt" if states[i][0] == "invalid" else "duplicate_stt")
                  + "_between_two_valid_unique_neighbours_two_apart" + ("" if changed else "_value_unchanged"))
        rows[i] = replace(row, source_locator=replace(row.source_locator, raw_stt=raw, inferred_stt=str(number), inference_reason=reason, requires_bu_review=changed))
        done += 1
        LOGGER.info("stt_recovery page=%s row_index=%s inferred=%s changed=%s", row.source_locator.page, row.source_locator.row_index, number, changed)
    return done


def append_continuation(table: ExtractedTable, rows: list[ExtractedRow]) -> None:
    if parser_options.current().stt_recovery:
        recover_stt(table.rows, rows, table.headers)       # before the merge decision: the merge needs a valid STT on the last row of the page
    last, first = table.rows[-1], rows[0]
    columns = number_columns(table.headers)
    previous = source_number(last.cells, columns) or last.source_locator.inferred_stt
    current = source_number(first.cells, columns)
    # Require a blank STT or explicit repeat plus evidence the previous table reached the page edge.
    repeated = current == previous and table.open_bottom
    blank_number = bool(columns) and all(not first.cells[i].strip()
                                         for i in columns if i < len(first.cells))
    if len(last.cells) == len(first.cells) == len(table.headers):
        if last.scan_grid and first.scan_grid:
            populated = {i for i, cell in enumerate(first.cells) if any(c.isalnum() for c in cell)}
            locations = {i for i, header in enumerate(table.headers) if header_key(header) in LOCATION_HEADERS}
            location_fragment = (table.open_bottom and blank_number and bool(populated)
                                 and populated <= locations and all(last.cells[i].strip() for i in populated)
                                 and any(last.cells[i].strip() for i in description_columns(table.headers)))
        else:
            location_fragment = False
    else:
        table.rows.extend(rows)
        return
    if (previous and (blank_number or repeated)) or location_fragment:
        merged = [a if a == b or not b else b if not a else a + "\n" + b
                  for a, b in zip(last.cells, first.cells)]
        raw_classification = "\n".join(dict.fromkeys(
            raw for raw in (last.source_locator.ocr_raw_classification,
                            first.source_locator.ocr_raw_classification) if raw
        ))
        table.rows[-1] = replace(last, cells=merged, source_locator=replace(
            last.source_locator, page_end=first.source_locator.page,
            page_end_bbox=first.source_locator.bbox,
            ocr_raw_classification=raw_classification or None))
        rows = rows[1:]
    table.rows.extend(rows)


DESCRIPTION_HEADERS = ("mô tả", "vấn đề tồn", "nội dung bất cập", "hiện trạng",
                       "tình trạng", "nội dung đã nghiệm thu", "defect", "lỗi")
LOCATION_HEADERS = {"hạng mục", "hệ thống", "vị trí", "vị trí / phạm vi", "nội dung"}


def description_columns(headers: list[str]) -> list[int]:
    return [i for i, title in enumerate(headers)
            if fold_ocr(title).startswith(tuple(fold_ocr(prefix) for prefix in DESCRIPTION_HEADERS))]


MIN_FUZZY_PREFIX = 5      # vocabulary prefixes shorter than this ("lỗi") stay exact: one wrong letter would turn too many ordinary words into a match


def fuzzy_description_prefix(title: str) -> str | None:
    """Parser mode v2: the DESCRIPTION_HEADERS prefix a scanned title matches with AT MOST ONE substituted character ("Ma tả vấn đề" -> "mô tả"), or None. Exact matches are left to `description_columns`.
    No word is added to the vocabulary, the tolerance is one character of the folded text, and a table is still accepted only if its rows carry numbered STT cells (see extract_scan_grid)."""
    folded = fold_ocr(title)
    for prefix in DESCRIPTION_HEADERS:
        key = fold_ocr(prefix)
        if len(key) >= MIN_FUZZY_PREFIX and len(folded) >= len(key) and one_substitution(folded[:len(key)], key):
            return prefix
    return None


def tolerant_headers(headers: list[str]) -> list[str]:
    """Rewrite a description title read with one wrong character to the vocabulary prefix (+ the rest of the OCR text) so every later `description_columns` call sees it as a correctly read title."""
    result = []
    for title in headers:
        prefix = None if description_columns([title]) else fuzzy_description_prefix(title)
        if prefix is None:
            result.append(title)
            continue
        key_length = len(fold_ocr(prefix))
        result.append(prefix + (title[key_length:] if len(fold_ocr(title)) == len(title) else ""))
    return result


def annotate_table(table: ExtractedTable) -> None:
    numbers = number_columns(table.headers)
    location = [i for i, title in enumerate(table.headers) if header_key(title) in LOCATION_HEADERS]
    if not numbers:
        return
    identifiers = [row.source_locator.inferred_stt or source_number(row.cells, numbers) for row in table.rows]
    parent_ids = {".".join(parts[:i]) for identifier in identifiers if identifier
                  for parts in [identifier.split(".")] for i in range(1, len(parts))}
    group = ""
    headings: dict[str, str] = {}
    classification = next((j for j, title in enumerate(table.headers) if header_key(title) in
                           {"phân loại", "phân loại theo mảng việc", "phân loại mảng việc"}), None)
    for i, (row, identifier) in enumerate(zip(table.rows, identifiers)):
        label = next((row.cells[j].strip() for j in location if j < len(row.cells)
                      and row.cells[j].strip()), "")
        populated = {j for j, value in enumerate(row.cells) if value.strip()} - set(numbers)
        heading = identifier in parent_ids or bool(
            identifier and label and row.spanning_title and populated <= set(location))
        if heading:
            title = label or next((row.cells[j].strip() for j in sorted(populated)), "")
            headings[identifier] = title
            if "." not in identifier:
                group = title
                headings = {identifier: title}
        parts = identifier.split(".") if identifier else []
        ancestors = [headings[prefix] for n in range(1, len(parts))
                     if (prefix := ".".join(parts[:n])) in headings and headings[prefix]]
        context = " / ".join(dict.fromkeys(ancestors)) or group
        locator = replace(row.source_locator, source_stt=identifier)
        if row.scan_grid and classification is not None and classification < len(row.cells):
            raw = row.cells[classification]
            if raw.strip():
                locator = replace(locator, ocr_raw_classification=locator.ocr_raw_classification or raw)
                label = OCR_CLASSIFICATIONS.get(classification_key(raw))
                if label:
                    cells = row.cells.copy()
                    cells[classification] = label
                    row = replace(row, cells=cells)
        table.rows[i] = replace(row, group=context, group_heading=heading, source_locator=locator)


def image_boxes(page) -> list[tuple]:
    bounds = page.bbox
    boxes = []
    for image in page.images:
        box = (max(image["x0"], bounds[0]), max(image["top"], bounds[1]),
               min(image["x1"], bounds[2]), min(image["bottom"], bounds[3]))
        if box[2] > box[0] and box[3] > box[1] and box not in boxes:
            boxes.append(box)
    return sorted(boxes, key=lambda box: (box[1], box[0]))


def uncovered_image_regions(box, text_tables) -> list[tuple]:
    # A table backed by real cells is stronger evidence than a stray text character.
    if any(t[0] <= box[0] + 2 and t[1] <= box[1] + 2 and
           t[2] >= box[2] - 2 and t[3] >= box[3] - 2 for t in text_tables):
        return []
    # Subtract already extracted table rectangles before OCR. Preserve uncovered margins.
    regions = [box]
    for table in text_tables:
        next_regions = []
        for x0, top, x1, bottom in regions:
            left, upper, right, lower = (max(x0, table[0]), max(top, table[1]),
                                         min(x1, table[2]), min(bottom, table[3]))
            if left >= right or upper >= lower:
                next_regions.append((x0, top, x1, bottom))
                continue
            next_regions.extend(r for r in (
                (x0, top, x1, upper), (x0, lower, x1, bottom),
                (x0, upper, left, lower), (right, upper, x1, lower),
            ) if r[2] - r[0] >= 3 and r[3] - r[1] >= 3)
        regions = next_regions
    return regions


def ocr_matrix(lines: list[list[str]]) -> list[list[str]]:
    header = locate_ocr_header(lines)
    # Tesseract's line segments are not table cells. Supply the complete block
    # when its line geometry cannot guarantee one cell per header.
    if (header is not None and description_columns(lines[header])
            and all(len(row) == len(lines[header]) and SOURCE_NUMBER.fullmatch(row[0])
                    for row in lines[header + 1:])):
        return lines[header:]
    text = "\n".join(" ".join(line) for line in lines)
    return [OCR_HEADER, [text]] if text.strip() else []


def inherited_grid(page, image, previous: ExtractedTable | None):
    """Parser mode v2 (C.1): a short continuation page (too few rules to detect a grid alone) takes the column rules of the previous page's table, but only when
    that table was an accepted scan grid ending on the page before and the geometric evidence of detect_continuation_grid is complete."""
    if not (previous and previous.rows and previous.column_starts):
        return None
    last = previous.rows[-1]
    if not last.scan_grid or last.source_locator.bbox is None or (last.source_locator.page_end or last.source_locator.page) != page.page_number - 1:
        return None
    x0, top, x1, bottom = page.bbox
    heights = [row.source_locator.bbox[3] - row.source_locator.bbox[1] for row in previous.rows
               if row.scan_grid and row.source_locator.bbox and row.source_locator.page == page.page_number - 1]
    if not heights:
        return None
    boundaries = [*previous.column_starts, last.source_locator.bbox[2]]
    reference = [(x - x0) / (x1 - x0) for x in boundaries]
    return detect_continuation_grid(image, reference, max(heights) / (bottom - top))


def extract_scan_grid(page, language: str, previous: ExtractedTable | None):
    with page.to_image(resolution=300).original as image:
        if not isinstance(image, Image.Image):
            return None
        grid = detect_grid(image)
        if grid is None and parser_options.current().is_v2:
            grid = inherited_grid(page, image, previous)
        if grid is None:
            return None
        x0, top, x1, bottom = page.bbox
        xs = tuple(x0 + x * (x1 - x0) / grid.width for x in grid.xs)
        ys = tuple(top + y * (bottom - top) / grid.height for y in grid.ys)
        starts = xs[:-1]
        adjacent_grid = bool(previous and previous.rows and
                       (previous.rows[-1].source_locator.page_end or
                        previous.rows[-1].source_locator.page) == page.page_number - 1 and
                       len(previous.column_starts) == len(starts) and ys[0] - top <= 90 and
                       all(abs(a-b) <= 5 for a,b in zip(previous.column_starts, starts)))
        follows = False
        if adjacent_grid:
            left = round(grid.xs[0] * image.width / grid.width)
            right = round(grid.xs[1] * image.width / grid.width)
            upper = round(grid.ys[0] * image.height / grid.height)
            lower = round(grid.ys[1] * image.height / grid.height)
            with image.crop((left + 5, upper + 4, right - 5, lower - 4)) as first_cell:
                follows = fold_ocr(recognize_cell(first_cell, "eng", "--psm 7")) != "stt"
        raw_classifications: dict[int, str] = {}
        matrix = ocr_grid(image, grid, language, has_header=not follows,
                          continuation_headers=previous.headers if follows else None,
                          raw_classifications=raw_classifications,
                          ocr_scale=ocr_scale(page) if parser_options.current().is_v2 else 1.0)
    if not follows:
        if parser_options.current().is_v2:
            matrix[0] = tolerant_headers(matrix[0])
        # Accept a header when readable issue columns and numbered rows corroborate it.
        if not description_columns(matrix[0]) or sum(
                bool(SOURCE_NUMBER.fullmatch(row[0])) for row in matrix[1:]
        ) < max(2, (len(matrix) - 1) // 2):
            return None
        matrix[0][0] = "STT"
        for index, heading in enumerate(matrix[0]):
            folded = "".join(c for c in unicodedata.normalize("NFD", heading.lower())
                             if not unicodedata.combining(c))
            if re.fullmatch(r"[^\w]*phan\s+loai[^\w]*", folded):
                matrix[0][index] = "Phân loại"
    boxes = [(xs[0], y, xs[-1], next_y) for y, next_y in zip(ys, ys[1:])]
    return (xs[0], ys[0], xs[-1], ys[-1]), matrix, starts, boxes, raw_classifications


def parse_pdf(
    path: Path, original_filename: str, *, ocr_language: str = "vie+eng",
    batch_id: object = None,
    on_page_matrices: Callable[[int, list[dict]], None] | None = None,
    options: parser_options.ParserOptions | None = None,
) -> ParsedDocument:
    """Parse one PDF. `options=None` is the legacy parser, whatever is current elsewhere: the mode is decided by the caller of THIS call and is restored on exit."""
    with parser_options.use(options):
        return _parse_pdf(path, original_filename, ocr_language=ocr_language, batch_id=batch_id, on_page_matrices=on_page_matrices)


def _parse_pdf(
    path: Path, original_filename: str, *, ocr_language: str = "vie+eng",
    batch_id: object = None,
    on_page_matrices: Callable[[int, list[dict]], None] | None = None,
) -> ParsedDocument:
    tables: list[ExtractedTable] = []
    page_texts: list[str] = []
    failed_pages: list[int] = []
    page_results: list[dict] = []
    ocr_errors = (PDFException, pytesseract.TesseractError,
                  pytesseract.TesseractNotFoundError, OSError, RuntimeError, ValueError)
    try:
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                page_started = monotonic()
                page_number = page.page_number
                issues: list[dict] = []
                try:
                    text = page.extract_text() or ""
                    entries = []
                    supplemented = {}
                    row_boxes = {}  # digital table rows: the source highlight needs them
                    merged_titles = set()
                    scan_boxes = {}
                    scan_classifications = {}
                    ocr_regions = 0
                    # PDF fonts with missing Unicode mappings can expose only CID placeholders.
                    readable = re.sub(r"\(cid:\d+\)|[\ufffd\x00]", "", text)
                    mode = "text" if any(char.isalnum() for char in readable) else "ocr"
                    if mode == "text":
                        found = []
                        for table in page.find_tables():
                            matrix = extract_text_table(table)
                            if any(any(cell is not None for cell in row) for row in matrix):
                                found.append((table, matrix))
                                for i, table_row in enumerate(table.rows):
                                    row_boxes[id(matrix), i] = tuple(table_row.bbox)
                                starts = tuple(col.bbox[0] for col in table.columns)
                                entries.append((table.bbox, matrix, starts))
                                location_columns = [i for i, h in enumerate(matrix[0])
                                                    if header_key(h or "") in LOCATION_HEADERS]
                                description_indices = description_columns(
                                    [h or "" for h in matrix[0]])
                                for i, row in enumerate(table.rows[1:], 1):
                                    for j in location_columns:
                                        cell = row.cells[j] if j < len(row.cells) else None
                                        if cell and any(k < len(starts) and
                                                        cell[0] < starts[k] < cell[2] - 1
                                                        for k in description_indices):
                                            merged_titles.add((id(matrix), i))
                        # Mask only populated digital cells. Empty cells can contain a
                        # raster scan or handwritten image even within a readable table.
                        digital_boxes = [cell for table, matrix in found
                                         for i, row in enumerate(table.rows)
                                         for j, cell in enumerate(row.cells)
                                         if cell and j < len(matrix[i]) and matrix[i][j]
                                         and page.crop(cell).chars]
                        if not found:
                            entries.append((None, [TEXT_HEADER, [text]], ()))
                        processed_regions = set()
                        for image in image_boxes(page):
                            for box in uncovered_image_regions(image, digital_boxes):
                                cell_match = next((
                                    (matrix, i, j) for table, matrix in found
                                    for i, row in enumerate(table.rows) if i > 0
                                    for j, cell in enumerate(row.cells) if cell and j < len(matrix[i])
                                    and cell[0] <= box[0] and cell[1] <= box[1]
                                    and cell[2] >= box[2] and cell[3] >= box[3]
                                ), None)
                                if box in processed_regions:
                                    continue
                                processed_regions.add(box)
                                ocr_regions += 1
                                try:
                                    cropped = page.crop(box)
                                    lines = ocr_rows(cropped, ocr_language)
                                except ocr_errors:
                                    issues.append({"code": "ocr_region_failed", "bbox": box})
                                    continue
                                if not lines:
                                    issues.append({"code": "ocr_region_unreadable", "bbox": box})
                                    continue
                                known_lines = {normalized_text(line) for line in
                                               (cropped.extract_text() or "").splitlines() if line.strip()}
                                unique = [line for line in lines
                                          if normalized_text(" ".join(line)) not in known_lines]
                                if unique:
                                    image_text = "\n".join(" ".join(line) for line in unique)
                                    text += "\n" + image_text
                                    if cell_match:
                                        issues.append({"code": "ocr_cell_check_original", "bbox": box})
                                        matrix, i, j = cell_match
                                        supplemented[id(matrix), i] = box
                                        matrix[i][j] = "\n".join(part for part in (
                                            matrix[i][j], image_text) if part)
                                    else:
                                        entries.append((box, ocr_matrix(unique), ()))
                        if ocr_regions:
                            mode = "hybrid"
                    else:
                        ocr_regions = 1
                        # v2: a scan page is read at the size the embedded scan can support (see ocr_grid.ocr_scale); legacy keeps 300 dpi
                        lines = ocr_rows(page, ocr_language, round(RENDER_DPI * ocr_scale(page)) if parser_options.current().is_v2 else 300)
                        text = "\n".join(" ".join(line) for line in lines)
                        if text.strip():
                            previous = tables[-1] if tables else None
                            grid = extract_scan_grid(page, ocr_language, previous)
                            if grid:
                                box, matrix, starts, row_boxes, raw_classifications = grid
                                entries.append((box, matrix, starts))
                                scan_boxes[id(matrix)] = row_boxes
                                scan_classifications[id(matrix)] = raw_classifications
                            else:
                                entries.append((None, ocr_matrix(lines), ()))
                        else:
                            issues.append({"code": "ocr_page_unreadable"})
                    page_texts.append(text)
                    entries.sort(key=lambda entry: (entry[0][1], entry[0][0]) if entry[0] else (0, 0))
                    if on_page_matrices:
                        on_page_matrices(page_number, [
                            {"table_index": index, "bbox": box, "cells": matrix,
                             "raw_classifications": scan_classifications.get(id(matrix), {})}
                            for index, (box, matrix, _) in enumerate(entries)
                        ])
                    for table_index, (box, matrix, starts) in enumerate(entries):
                        if not matrix:
                            continue
                        headers = [cell or "" for cell in matrix[0]]
                        previous = tables[-1] if tables else None
                        adjacent = bool(previous and starts and previous.column_starts
                                        and len(starts) == len(previous.column_starts)
                                        and all(abs(a - b) <= 5 for a, b in zip(starts, previous.column_starts))
                                        and (previous.rows[-1].source_locator.page_end or
                                             previous.rows[-1].source_locator.page) == page_number - 1)
                        headerless = bool(adjacent and number_columns(previous.headers)
                                          and len(headers) == len(previous.headers)
                                          and not number_columns(headers) and not description_columns(headers)
                                          and box[1] - page.bbox[1] <= 90)
                        if headerless:
                            headers = previous.headers
                        row_offset = 0 if headerless else 1
                        boxes = scan_boxes.get(id(matrix))
                        classification = scan_classifications.get(id(matrix), {})
                        rows = [
                            ExtractedRow([cell or "" for cell in cells],
                                         SourceLocator(original_filename, page_number, table_index,
                                                       row_index, bbox=(boxes[row_index + row_offset] if boxes else
                                                           box if not starts else (
                                                               supplemented.get((id(matrix), row_index + row_offset))
                                                               or row_boxes.get((id(matrix), row_index + row_offset)))),
                                                       ocr_raw_classification=classification.get(row_index + row_offset)),
                                         spanning_title=(id(matrix), row_index + (0 if headerless else 1))
                                         in merged_titles, scan_grid=bool(boxes),
                                         ocr_supplemented=(id(matrix), row_index + row_offset) in supplemented)
                            for row_index, cells in enumerate(matrix[0 if headerless else 1:])
                            if any(cell and cell.strip() for cell in cells)
                        ]
                        if not rows:
                            continue
                        open_bottom = bool(starts and box and page.bbox[3] - box[3] <= (80 if boxes else 54))
                        if adjacent and (previous.open_bottom or headerless) and (headerless or list(map(header_key, previous.headers)) ==
                                         list(map(header_key, headers))):
                            append_continuation(previous, rows)
                            previous.open_bottom = open_bottom
                        else:
                            tables.append(ExtractedTable(headers, rows, starts, open_bottom))
                    LOGGER.info("batch_id=%s page=%s parser=%s ocr_regions=%s",
                                batch_id, page_number, mode, ocr_regions)
                    if any(note["code"] != "ocr_cell_check_original" for note in issues):
                        failed_pages.append(page_number)
                        LOGGER.warning("batch_id=%s page=%s unreadable_region", batch_id, page_number)
                    page_results.append({"page": page_number, "parsed_text": text,
                                         "parser_mode": mode, "ocr_image_regions": ocr_regions,
                                         "review_notes": issues + ([{"code": "ocr_check_original"}]
                                                                   if ocr_regions else []),
                                         "parsed_table_structure": [
                                             {"rows": max(0, len(matrix) - (0 if id(matrix) in scan_boxes and
                                                       not number_columns(matrix[0]) else 1)),
                                              "columns": max((len(row) for row in matrix), default=0)}
                                             for _, matrix, _ in entries],
                                         "elapsed_seconds": round(monotonic() - page_started, 3)})
                except ocr_errors:
                    LOGGER.warning("batch_id=%s page=%s parse_failed", batch_id, page_number)
                    failed_pages.append(page_number)
                    page_results.append({"page": page_number, "parse_error": "page_failed",
                                         "review_notes": [{"code": "page_failed"}],
                                         "elapsed_seconds": round(monotonic() - page_started, 3)})
            page_count = len(pdf.pages)
    except (PDFException, OSError, ValueError) as exc:
        raise PdfParseError("PDF không đọc được hoặc cần mật khẩu.") from exc
    if not page_count:
        raise PdfParseError("PDF không có trang.")
    if parser_options.current().stt_recovery:
        for table in tables:
            recover_stt(table.rows, [], table.headers)
    for table in tables:
        annotate_table(table)
    return ParsedDocument(tables, "\n\n".join(page_texts), page_count,
                          tuple(failed_pages), page_results)
