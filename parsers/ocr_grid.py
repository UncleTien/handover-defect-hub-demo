"""Recover ruled scan tables from the rendered page and Tesseract word boxes."""

from collections import Counter
from dataclasses import dataclass
import re
from statistics import median
import unicodedata

from PIL import Image, ImageDraw, ImageFilter, ImageOps
import pytesseract
from pytesseract import Output

from parsers import options as parser_options

SOURCE_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)*\.?")

# Parser mode v2: how large the scanned text is shown to Tesseract. Pages are rendered at RENDER_DPI whatever the resolution of the scan embedded in the PDF; a 130 dpi scan is therefore enlarged 2.3x by interpolation,
# which blurs thin strokes and costs tone marks. In v2 the text is read at most V2_OCR_UPSAMPLE times larger than the embedded image (never enlarged beyond RENDER_DPI, never reduced below MIN_OCR_SCALE of it).
RENDER_DPI = 300
V2_OCR_UPSAMPLE = 1.5
MIN_OCR_SCALE = 0.3
V2_FAINT_THRESHOLD = 20      # ink threshold of the last grid-detection pass in v2 (the proven passes use 65 and 35)


def native_dpi(page) -> float | None:
    """Resolution of the largest image embedded in the page (pixels per inch of the page area it covers), or None when the page has no image."""
    images = [i for i in page.images if i.get("srcsize") and i["x1"] > i["x0"] and i["bottom"] > i["top"]]
    if not images:
        return None
    biggest = max(images, key=lambda i: (i["x1"] - i["x0"]) * (i["bottom"] - i["top"]))
    return biggest["srcsize"][0] / ((biggest["x1"] - biggest["x0"]) / 72.0)


def ocr_scale(page) -> float:
    """Factor (<= 1) by which the 300 dpi rendering is shrunk before OCR so the text is read V2_OCR_UPSAMPLE times larger than the embedded scan. 1.0 = unchanged."""
    dpi = native_dpi(page)
    if not dpi:
        return 1.0
    return round(min(1.0, max(MIN_OCR_SCALE, V2_OCR_UPSAMPLE * dpi / RENDER_DPI)), 3)


def shrink(image: Image.Image, factor: float) -> Image.Image:
    if factor == 1.0:
        return image
    return image.resize((max(1, round(image.width * factor)), max(1, round(image.height * factor))), Image.Resampling.LANCZOS)


def fold_ocr(value: str) -> str:
    text = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def classification_key(value: str) -> str:
    return fold_ocr(re.sub(r"[|_—]", " ", value))


OCR_CLASSIFICATIONS = {classification_key(label): label for label in (
    "Bất cập thiết kế", "Bất cập thi công", "Bất cập vận hành", "Bất cập pháp lý",
)}


@dataclass(frozen=True)
class Grid:
    xs: tuple[int, ...]
    ys: tuple[int, ...]
    # Page coordinates are relative to this scan; use these to compare adjacent pages.
    width: int
    height: int


def line_runs(image: Image.Image, fraction: float) -> list[tuple[int, int, int]]:
    width, height = image.size
    data = image.tobytes()
    pattern = re.compile(rb"\xff{%d,}" % round(width * fraction))
    hits: list[tuple[int, int, int]] = []
    for index in range(height):
        row = data[index * width:(index + 1) * width]
        match = max(pattern.finditer(row), key=lambda item: item.end() - item.start(), default=None)
        if match:
            hits.append((index, match.start(), match.end()))
    groups: list[list[tuple[int, int, int]]] = []
    for hit in hits:
        if not groups or hit[0] - groups[-1][-1][0] > 2:
            groups.append([])
        groups[-1].append(hit)
    return [(int(median(i for i, _, _ in group)), min(a for _, a, _ in group),
             max(b for _, _, b in group)) for group in groups if len(group) <= 7]


def broken_row_rules(ink: Image.Image, rows: list[int], cols: list[int]) -> list[int]:
    """Recover interrupted rules only inside an already identified grid."""
    width = ink.width
    data = ink.tobytes()
    long_run = re.compile(rb"\xff{%d,}" % max(12, round((cols[-1] - cols[0]) * .03)))
    groups: list[list[int]] = []
    for y in range(rows[0] + 1, rows[-1]):
        segments = list(long_run.finditer(data[y * width + cols[0]:y * width + cols[-1]]))
        if not (segments and segments[0].start() < cols[1] - cols[0]
                and segments[-1].end() > cols[-2] - cols[0]
                and sum(run.end() - run.start() for run in segments) >= .45 * (cols[-1] - cols[0])):
            continue
        if not groups or y - groups[-1][-1] > 3:
            groups.append([])
        groups[-1].append(y)
    recovered = [int(median(group)) for group in groups if len(group) <= 7]
    # Separate weak rules from existing rules and the line immediately below them.
    min_gap = max(12, round(width * .023))
    typical_gap = median(b - a for a, b in zip(rows, rows[1:]))
    return [y for y in recovered if all(abs(y - known) >= min_gap for known in rows)
            and any(a < y < b and b - a >= typical_gap for a, b in zip(rows, rows[1:]))
            and all(abs(y - other) >= min_gap for other in recovered if y != other)]


def detect_grid(image: Image.Image, *, v2: bool | None = None) -> Grid | None:
    """Grid of a ruled scan page. `v2=None` follows the parser mode of the current `parse_pdf` call (legacy unless the call asked for v2)."""
    if v2 is None:
        v2 = parser_options.current().is_v2
    if v2:
        # V2_FAINT_THRESHOLD: a last, fainter pass for scans whose rules are too light for 65 and 35. It cannot accept a page by itself: extract_scan_grid still needs a readable description column and numbered rows.
        return detect_grid_at_threshold_v2(image, 65) or detect_grid_at_threshold_v2(image, 35) or detect_grid_at_threshold_v2(image, V2_FAINT_THRESHOLD)
    # Keep the proven dark-rule path; only relax contrast for pages it cannot detect.
    return detect_grid_at_threshold(image, 65) or detect_grid_at_threshold(image, 35)


def detect_grid_at_threshold(image: Image.Image, threshold: int) -> Grid | None:
    size = (min(image.width, 850), round(image.height * min(image.width, 850) / image.width))
    ink = ImageOps.invert(image.convert("L").resize(size, Image.Resampling.BILINEAR))
    ink = ink.filter(ImageFilter.MaxFilter(3)).point(lambda value: 255 if value >= threshold else 0)
    horizontal = line_runs(ink, 0.55)
    if len(horizontal) < 4:
        return None
    left = int(median(a for _, a, _ in horizontal))
    right = int(median(b for _, _, b in horizontal))
    rows = [i for i, a, b in horizontal if abs(a - left) < 18 and abs(b - right) < 18]
    if len(rows) < 4 or rows[-1] - rows[0] < 90 or min(b-a for a,b in zip(rows, rows[1:])) < 11:
        return None
    # Measure columns inside the table band, even for a short final-page table.
    band = ink.crop((0, rows[0], ink.width, rows[-1] + 1))
    vertical = line_runs(band.transpose(Image.Transpose.TRANSPOSE), 0.66)
    cols = [i for i, _, _ in vertical if left - 4 <= i <= right + 4]
    if len(cols) < 4 or abs(cols[0] - left) > 8:
        return None
    if right - cols[-1] > 14:
        cols.append(right)
    if len(cols) > 14 or min(b - a for a, b in zip(cols, cols[1:])) < 12:
        return None
    rows = sorted(rows + broken_row_rules(ink, rows, cols))
    return Grid(tuple(cols), tuple(rows), *ink.size)


# --- Parser mode v2 (C.1, frozen: experiments/c1_parser/FROZEN.txt; copied verbatim, only the main function is renamed) -----------------------------------------------------------------
# Every constant below is relative or geometric; none comes from a coordinate, a column count or a text of any benchmark.
WEAK_RATIO = 0.3              # weak ink threshold = 30% of the proven threshold in use (65 -> 20, 35 -> 10): the second pass only looks for faint rules
WEAK_CONTINUITY = 0.85        # a weak vertical rule must stay unbroken over 85% of the table frame height (the proven pass keeps 66%); text cannot do that
SAME_RULE_PX = 4              # two rules closer than this (on the 850 px scale) are the same rule; same tolerance the proven code uses for the table edges
MAX_WEAK_DENSITY = 0.5        # skip the weak pass when more than half of the frame is dark at the weak threshold (noisy or shaded scan)
EDGE_TOLERANCE_PX = 18        # existing tolerance of the proven code for rule ends
CONTINUATION_TOLERANCE_PX = 6  # an inherited column rule must be found within 6 px (<1% of the page width) of where the previous page put it
MIN_CONTINUATION_BAND = 0.03  # a continuation frame must be at least 3% of the page height tall


def ink_levels(image: Image.Image) -> Image.Image:
    size = (min(image.width, 850), round(image.height * min(image.width, 850) / image.width))
    return ImageOps.invert(image.convert("L").resize(size, Image.Resampling.BILINEAR)).filter(ImageFilter.MaxFilter(3))


def binarize(levels: Image.Image, threshold: int) -> Image.Image:
    return levels.point(lambda value: 255 if value >= threshold else 0)


def dark_share(image: Image.Image) -> float:
    data = image.tobytes()
    return data.count(b"\xff") / len(data) if data else 0.0


def merge_rules(strong: list[int], weak: list[int]) -> list[int]:
    merged = sorted(strong)
    for position in weak:
        if all(abs(position - known) > SAME_RULE_PX for known in merged):
            merged.append(position)
            merged.sort()
    return merged


def connected(ink: Image.Image, xs: list[int], y0: int, y1: int) -> bool:
    """True when at least half of the vertical rules xs stay unbroken (WEAK_CONTINUITY of the height) between y0 and y1: the rule at y1 is joined to the table."""
    if not xs:
        return False
    if y1 - y0 < 2:
        return True
    segment = ink.crop((0, y0, ink.width, y1 + 1)).transpose(Image.Transpose.TRANSPOSE)
    found = [i for i, _, _ in line_runs(segment, WEAK_CONTINUITY)]
    return 2 * sum(any(abs(f - x) <= SAME_RULE_PX for f in found) for x in xs) >= len(xs)


def bounded_rows(ink_weak: Image.Image, rows: list[int], left: int, right: int, anchors: list[int]) -> list[int]:
    """Add faint row rules inside the frame and grow the frame by neighbouring faint rules.

    A rule outside the frame is accepted only if the table's vertical rules (`anchors`: proven and faint ones) run unbroken down to it: a table's bottom rule is
    joined by the vertical rules, a footer or signature line is not. There is deliberately no distance limit: a row split across two pages runs to the page end and can be
    far taller than any other row.
    """
    candidates = sorted(y for y, a, b in line_runs(ink_weak, 0.55) if abs(a - left) < EDGE_TOLERANCE_PX and abs(b - right) < EDGE_TOLERANCE_PX)
    min_gap = max(12, round(ink_weak.width * .023))     # same minimum spacing the proven code uses for recovered rules
    rows = sorted(rows)
    for y in candidates:
        if rows[0] < y < rows[-1] and all(abs(y - known) >= min_gap for known in rows):
            rows.append(y)
            rows.sort()
    grew = True
    while grew:
        grew = False
        below = [y for y in candidates if y - rows[-1] >= min_gap]
        if below and connected(ink_weak, anchors, rows[-1], min(below)):
            rows.append(min(below))
            grew = True
        above = [y for y in candidates if rows[0] - y >= min_gap]
        if above and connected(ink_weak, anchors, max(above), rows[0]):
            rows.insert(0, max(above))
            grew = True
    return rows


def detect_grid_at_threshold_v2(image: Image.Image, threshold: int) -> Grid | None:
    levels = ink_levels(image)
    ink = binarize(levels, threshold)
    # Pass 1 (unchanged): the table frame comes from the horizontal rules at the proven threshold.
    horizontal = line_runs(ink, 0.55)
    if len(horizontal) < 4:
        return None
    left = int(median(a for _, a, _ in horizontal))
    right = int(median(b for _, _, b in horizontal))
    rows = [i for i, a, b in horizontal if abs(a - left) < 18 and abs(b - right) < 18]
    if len(rows) < 4 or rows[-1] - rows[0] < 90 or min(b-a for a,b in zip(rows, rows[1:])) < 11:
        return None
    # Proven vertical rules inside the frame.
    band = ink.crop((0, rows[0], ink.width, rows[-1] + 1))
    vertical = line_runs(band.transpose(Image.Transpose.TRANSPOSE), 0.66)
    cols = [i for i, _, _ in vertical if left - 4 <= i <= right + 4]
    # Pass 2: faint rules, only inside a frame that pass 1 already established.
    ink_weak = binarize(levels, max(1, round(WEAK_RATIO * threshold)))
    anchors = cols
    original_band = ink_weak.crop((0, rows[0], ink.width, rows[-1] + 1))
    if dark_share(original_band) <= MAX_WEAK_DENSITY:       # the table's own vertical rules, faint ones included, tie new rules to the table
        anchors = merge_rules(cols, [i for i, _, _ in line_runs(original_band.transpose(Image.Transpose.TRANSPOSE), WEAK_CONTINUITY)
                                     if left - 4 <= i <= right + 4])
    rows = bounded_rows(ink_weak, rows, left, right, anchors)
    weak_band = ink_weak.crop((0, rows[0], ink.width, rows[-1] + 1))
    if dark_share(weak_band) <= MAX_WEAK_DENSITY:
        weak = [i for i, _, _ in line_runs(weak_band.transpose(Image.Transpose.TRANSPOSE), WEAK_CONTINUITY) if left - 4 <= i <= right + 4]
        cols = merge_rules(cols, weak)
    if len(cols) < 4 or abs(cols[0] - left) > 8:
        return None
    if right - cols[-1] > 14:
        cols.append(right)
    if len(cols) > 14 or min(b - a for a, b in zip(cols, cols[1:])) < 12:
        return None
    rows = sorted(rows + broken_row_rules(ink, rows, cols))
    return Grid(tuple(cols), tuple(rows), *ink.size)


def detect_continuation_grid(image: Image.Image, reference_xs: list[float], reference_row_height: float,
                             thresholds: tuple[int, ...] = (35, round(WEAK_RATIO * 35))) -> Grid | None:
    """Grid of a continuation page that only has a short table, built on the column rules of the previous page.

    reference_xs: column boundaries of the previous table as fractions of the page width (outer edges included);
    reference_row_height: kept for the call signature (no longer used to limit the chain).
    Evidence required, all of it: at least two horizontal rules with the same left/right ends as the previous table, each chained to the previous one by the inherited
    column rules; and EVERY previous column boundary (outer edges included) present as an unbroken vertical rule over the
    chained frame. Anything less returns None: nothing is inherited without evidence.
    """
    levels = ink_levels(image)
    width, height = levels.size
    ref = [round(f * width) for f in reference_xs]
    left, right = ref[0], ref[-1]
    min_gap = max(12, round(width * .023))
    for threshold in thresholds:
        ink = binarize(levels, threshold)
        candidates = sorted(y for y, a, b in line_runs(ink, 0.55) if abs(a - left) < EDGE_TOLERANCE_PX and abs(b - right) < EDGE_TOLERANCE_PX)
        chain: list[int] = []
        for y in candidates:
            if not chain:
                chain = [y]
            elif y - chain[-1] < min_gap:
                continue
            elif connected(ink, ref, chain[-1], y):
                chain.append(y)
            elif len(chain) >= 2:
                break
            else:
                chain = [y]
        if len(chain) < 2 or chain[-1] - chain[0] < MIN_CONTINUATION_BAND * height:
            continue
        band = ink.crop((0, chain[0], width, chain[-1] + 1))
        found = [i for i, _, _ in line_runs(band.transpose(Image.Transpose.TRANSPOSE), WEAK_CONTINUITY)]
        positions = []
        for x in ref:
            near = [i for i in found if abs(i - x) <= CONTINUATION_TOLERANCE_PX]
            if not near:
                break
            positions.append(min(near, key=lambda i: abs(i - x)))
        else:
            if all(b - a >= 12 for a, b in zip(positions, positions[1:])):
                return Grid(tuple(positions), tuple(chain), width, height)
    return None


def is_known_label(text: str) -> bool:
    return classification_key(text) in OCR_CLASSIFICATIONS


def band_texts(band: Image.Image, language: str, psm: int, scale: float, ys: list[int], rows_count: int) -> list[str]:
    """Tesseract on one column band (shrunk by `scale`, 1.0 = as is); the words are given back to the grid rows by the vertical middle of their boxes."""
    data = pytesseract.image_to_data(shrink(band, scale), lang=language, config=f"--psm {psm}", output_type=Output.DICT, timeout=45)
    if scale != 1.0:          # the boxes are in the shrunk image: bring the vertical ones back to the rows of the grid
        for key in ("top", "height"):
            data[key] = [v / scale for v in data[key]]
    rows: list[dict[tuple, list[str]]] = [{} for _ in range(rows_count)]
    for i, value in enumerate(data["text"]):
        if not (word := value.strip()):
            continue
        mid = ys[0] + data["top"][i] + data["height"][i] / 2
        row = next((j for j in range(rows_count) if ys[j] <= mid < ys[j + 1]), None)
        if row is not None:
            line = tuple(data[key][i] for key in ("block_num", "par_num", "line_num"))
            rows[row].setdefault(line, []).append(word)
    return ["\n".join(" ".join(words) for words in lines.values()) for lines in rows]


def ocr_grid(image: Image.Image, grid: Grid, language: str, *, has_header: bool,
             continuation_headers: list[str] | None = None,
             raw_classifications: dict[int, str] | None = None,
             ocr_scale: float = 1.0) -> list[list[str]]:
    xs = [round(x * image.width / grid.width) for x in grid.xs]
    ys = [round(y * image.height / grid.height) for y in grid.ys]
    matrix = [[""] * (len(xs) - 1) for _ in range(len(ys) - 1)]
    headers = list(continuation_headers or [])
    if has_header:
        for left, right in zip(xs, xs[1:]):
            with image.crop((left + 5, ys[0] + 6, right - 5, ys[1] - 5)) as cell:
                headers.append(recognize_cell(cell, language, "--psm 6"))       # header cells stay at 300 dpi: shrunk, their small print is not read well enough to accept the table
    for col, (left, right) in enumerate(zip(xs, xs[1:])):
        heading = re.sub(r"^\W+|\W+$", "", fold_ocr(headers[col])) if col < len(headers) else ""
        band_language, psm = language, 6
        classification = heading in {"phan loai", "phan loai theo mang viec", "phan loai mang viec"}
        if "vie" in language.split("+"):
            if heading in {"hang muc", "he thong", "vi tri", "vi tri / pham vi"}:
                psm = 11
            elif classification:
                band_language, psm = "vie", 11
            elif heading.startswith(("van de ton", "mo ta", "hien trang", "noi dung bat cap",
                                     "phuong an", "de xuat", "huong xu ly")):
                # The English model wins on short Vietnamese words ("đơn" -> "don", "dầu" -> "dau").
                band_language = "vie"
        # Trim rules at column edges and mask row rules before text recognition.
        with image.crop((left + 3, ys[0], right - 3, ys[-1])).convert("L") as crop:
            draw = ImageDraw.Draw(crop)
            for y in ys:
                y -= ys[0]
                draw.rectangle((0, max(0, y - 2), crop.width, y + 2), fill=255)
            with (ImageOps.expand(crop, (16, 0), fill=255) if psm == 11 else crop.copy()) as band:
                texts = band_texts(band, band_language, psm, ocr_scale, ys, len(matrix))
                if classification and ocr_scale != 1.0:
                    # The classification labels are a closed set of phrases. A shrunk band reads thin scans better but can drop a thin letter ("thi" -> "th"); a full-size band can fail on blurred ones. Read both
                    # and keep the full-size reading only where the shrunk one is not a known label and the full-size one is.
                    full = band_texts(band, band_language, psm, 1.0, ys, len(matrix))
                    texts = [b if is_known_label(b) and not is_known_label(a) else a for a, b in zip(texts, full)]
        for row, text in enumerate(texts):
            matrix[row][col] = text
        if classification and band_language == "vie" and raw_classifications is not None:
            for row in range(int(has_header), len(matrix)):
                raw = matrix[row][col]
                if raw.strip():
                    raw_classifications[row] = raw
                    with image.crop((left + 5, ys[row] + 4, right - 5, ys[row + 1] - 3)) as cell:
                        if label := reread_classification(cell, raw):
                            matrix[row][col] = label
    if has_header:
        matrix[0] = [header or body for header, body in zip(headers, matrix[0])]
    for row in range(int(has_header), len(matrix)):
        matrix[row][0] = read_source_number(
            image, (xs[0], ys[row], xs[1], ys[row + 1]), matrix[row][0])
    return matrix


def read_source_number(image: Image.Image, box: tuple[int, int, int, int], initial: str) -> str:
    left, top, right, bottom = box
    initial = initial.strip()
    original = initial.rstrip(".") if SOURCE_NUMBER.fullmatch(initial) else ""
    if "." in original:
        return initial
    whitelist = "-c tessedit_char_whitelist=0123456789."
    with image.crop((left + 5, top + 4, right - 4, bottom - 4)).convert("L") as whole:
        full = recognize_cell(whole, "eng", f"--psm 11 {whitelist}")
        if SOURCE_NUMBER.fullmatch(full) and full.rstrip(".") != original:
            with whole.resize((whole.width * 2, whole.height * 2)) as large:
                second = recognize_cell(large, "eng", f"--psm 11 {whitelist}")
            if full.rstrip(".") == second.rstrip("."):
                return full
    # The printed STT starts at the top of the cell; crop out bleed below and side rules.
    with image.crop((left + 5, top + 4, right - 4, min(bottom - 4, top + 58))).convert("L") as cell, \
         cell.point(lambda v: 0 if v < 165 else 255) as dark:
        first = recognize_cell(dark, "eng", f"--psm 7 {whitelist}")
        if original and first.rstrip(".") == original:
            return initial
        second = recognize_cell(dark, "eng", f"--psm 13 {whitelist}")
        if SOURCE_NUMBER.fullmatch(first) and first.rstrip(".") == second.rstrip("."):
            return first
        third = recognize_cell(cell, "eng", f"--psm 7 {whitelist}")
        votes = Counter(value.rstrip(".") for value in (first, second, third)
                        if SOURCE_NUMBER.fullmatch(value))
        if agreed := next((number for number, count in votes.items() if count >= 2), None):
            return agreed
        if not original and votes:
            with cell.point(lambda v: 0 if v < 190 else 255) as contrast, \
                 contrast.resize((cell.width * 2, cell.height * 2)) as large:
                wide_first = recognize_cell(large, "eng", f"--psm 7 {whitelist}")
                wide_second = recognize_cell(large, "eng", f"--psm 13 {whitelist}")
            if SOURCE_NUMBER.fullmatch(wide_first) and wide_first.rstrip(".") == wide_second.rstrip("."):
                return wide_first
    return initial


def one_substitution(read: str, expected: str) -> bool:
    """Same length and at most one differing character; missing or extra letters do not qualify."""
    return len(read) == len(expected) and sum(x != y for x, y in zip(read, expected)) <= 1


def nearest_classification(words: list[str]) -> str | None:
    """The one known label whose two suffix words each differ by at most one substituted character."""
    matches = [label for key, label in OCR_CLASSIFICATIONS.items()
               if all(one_substitution(read, expected)
                      for read, expected in zip(words[2:], key.split()[2:]))]
    return matches[0] if len(matches) == 1 else None


def reread_classification(image: Image.Image, raw: str) -> str | None:
    words = classification_key(raw).split()
    if len(words) != 4 or words[:2] != ["bat", "cap"]:
        return None
    # Missing or extra letters still need two confirming re-reads below; a substitution does not.
    if label := nearest_classification(words):
        return label
    for key, label in OCR_CLASSIFICATIONS.items():
        _, _, head, tail = key.split()
        if words[2:] != [head[1:], tail]:
            continue
        # The band already supplied the label prefix. Require both reads to see the full suffix.
        with image.convert("L") as gray, gray.point(lambda v: 0 if v < 165 else 255) as dark:
            for psm in (6, 11):
                reread = classification_key(recognize_cell(dark, "vie", f"--psm {psm}")).split()
                if len(reread) != 4 or reread[2:] != [head, tail]:
                    return None
        return label
    return None


def recognize_cell(image: Image.Image, language: str, config: str) -> str:
    with ImageOps.expand(image, border=15, fill="white") as margin:
        return pytesseract.image_to_string(margin, lang=language, config=config, timeout=45).strip()
