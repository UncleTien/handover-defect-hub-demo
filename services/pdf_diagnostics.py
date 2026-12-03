"""Private, optional traces. Normal application logs never contain PDF text."""

from dataclasses import asdict
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
from uuid import UUID

from config.settings import Settings
from services.sensitive_data_filter import redact_sensitive_text

LOGGER = logging.getLogger(__name__)
SECRET_FIELD = re.compile(r"authorization|api[ _-]?key|password|secret|access[ _-]?token",
                          re.IGNORECASE)
SECRET_TEXT = re.compile(r"""\b(?:Bearer\s+[^\s"',}]+|sk-(?:or-v1-)?[A-Za-z0-9_-]{12,})""", re.IGNORECASE)
SECRET_ASSIGNMENT = re.compile(
    rf"((?:{SECRET_FIELD.pattern})[\"']?\s*[:=]\s*)(?:\"(?:\\.|[^\"\\])*\"|'[^']*'|[^\s,}}]+)",
    re.IGNORECASE,
)


class PdfDiagnostics:
    def __init__(self, settings: Settings, batch_id: UUID, *, root: Path = Path("logs/pdf_diagnostics")):
        self.folder = None
        self.batch_id = batch_id
        self.raw = settings.pdf_diagnostics == "raw"
        self.key = settings.api_key
        self.mask_terms = settings.sensitive_mask_terms
        self.attempt_index = 0
        self.api_attempts: dict[int, list[dict]] = {}
        if settings.pdf_diagnostics == "off":
            return
        root = root / str(batch_id)
        try:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            index = 1
            while True:
                folder = root / f"attempt-{index:04d}"
                try:
                    folder.mkdir(mode=0o700)
                    break
                except FileExistsError:
                    index += 1
            self.folder = folder
            self.attempt_index = index
        except OSError:
            LOGGER.warning("batch_id=%s diagnostics_unavailable", batch_id)

    def scrub(self, value):
        if isinstance(value, dict):
            return {k: "[REDACTED]" if SECRET_FIELD.search(str(k)) else self.scrub(v)
                    for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.scrub(item) for item in value]
        if isinstance(value, str):
            if self.key:
                value = value.replace(self.key, "[REDACTED]")
            value = SECRET_TEXT.sub("[REDACTED]", value)
            value = SECRET_ASSIGNMENT.sub(r'\1"[REDACTED]"', value)
            return redact_sensitive_text(value, self.mask_terms)
        return value

    def write(self, stage: str, data: dict, chunk_index: int | None = None) -> None:
        if self.folder is None:
            return
        prefix = f"chunk-{chunk_index:04d}-" if chunk_index is not None else ""
        artifact = {"batch_id": str(self.batch_id), "attempt_index": self.attempt_index,
                    "chunk_index": chunk_index, **data}
        path = self.folder / f"{prefix}{stage}.json"
        try:
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                           encoding="utf-8") as stream:
                json.dump(self.scrub(artifact), stream, ensure_ascii=False, indent=2, default=str)
        except (OSError, TypeError, ValueError):
            LOGGER.warning("batch_id=%s chunk=%s diagnostics_write_failed", self.batch_id, chunk_index)

    def page_matrices(self, page: int, tables: list[dict]) -> None:
        structural = []
        for table in tables:
            cells = table.get("cells") or []
            structural.append({
                "table_index": table.get("table_index"),
                "bbox": table.get("bbox"),
                "row_count": len(cells),
                "cell_lengths": [[len(str(cell or "")) for cell in row] for row in cells],
                "classification_count": len(table.get("raw_classifications") or {}),
            })
        self.write(f"page-{page:04d}-matrices", {"page": page, "tables": structural})

    def locator(self, values: dict) -> dict:
        # OCR cell text can contain document data, so diagnostics retain only safe locator metadata.
        return {key: value for key, value in values.items()
                if key not in ("file", "ocr_raw_classification", "raw_stt")}

    def parser(self, document) -> None:
        if self.folder is None:
            return
        pages = [{k: v for k, v in page.items() if k != "parsed_text"}
                 for page in document.page_results]
        self.write("parser", {"pages": pages, "failed_pages": document.failed_pages})
        self.write("reconstructed", {"tables": [
            {"column_count": len(table.headers),
             "rows": [{"locator": self.locator(asdict(row.source_locator)),
                       "group_heading": row.group_heading, "cell_lengths": list(map(len, row.cells)),
                       }
                      for row in table.rows]}
            for table in document.tables
        ]})

    def request(self, index: int, payload: str, rows) -> None:
        if self.folder is None:
            return
        # Free-form document text can include PII. Retain request structure and a digest.
        parsed = json.loads(payload)
        self.write("request-redacted", {
            "fields": parsed["fields"], "column_count": len(parsed["headers"]),
            "context_chars": len(parsed["document_context"]),
            "payload_sha256": sha256(payload.encode()).hexdigest(),
            "rows": [{"source_row": n, "page": row.source_locator.page,
                      "page_end": row.source_locator.page_end, "source_stt": row.source_locator.source_stt,
                      "table_index": row.source_locator.table_index, "row_index": row.source_locator.row_index,
                      "cell_lengths": list(map(len, row.cells))}
                     for n, row in enumerate(rows)],
        }, index)
        if self.raw:
            self.write("request-raw", {"payload": parsed}, index)

    def api_attempt(self, index: int, attempt: int, outcome: str) -> None:
        if self.folder is not None:
            self.api_attempts.setdefault(index, []).append(
                {"provider_attempt_index": attempt, "outcome": outcome})

    def issues(self, stage: str, index: int, values: list[dict], rows, ids=()) -> None:
        if self.folder is None:
            return
        positions = {(row.source_locator.page, row.source_locator.table_index,
                      row.source_locator.row_index): n for n, row in enumerate(rows)}
        records = []
        for n, row in enumerate(values):
            locator = self.locator(row["source_locator"])
            source_row = positions.get(tuple(locator.get(k) for k in ("page", "table_index", "row_index")))
            record = {"source_row": source_row, "source_locator": locator, "stt": row["stt"]}
            if ids:
                record["issue_id"] = ids[n]
            records.append(record)
        self.write(stage, {"issues": records}, index)
