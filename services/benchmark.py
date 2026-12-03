"""Offline evaluation; never calls the extraction provider."""

from datetime import date, datetime
from difflib import SequenceMatcher
from decimal import Decimal
import re
import unicodedata

from services.export_headers import EXPORT_HEADERS
from services.issue_fields import ISSUE_FIELDS

FIELDS = (*ISSUE_FIELDS[:11], "canh_bao_qua_han", *ISSUE_FIELDS[11:])


def normalized(value: object) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, (date, Decimal)):
        return str(value)
    plain = "".join(c for c in unicodedata.normalize("NFD", str(value).casefold())
                    if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", plain))


def edit_distance(left: list[str], right: list[str]) -> int:
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            current.append(min(previous[j] + 1, current[-1] + 1,
                               previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def text_error(reference: str, prediction: str) -> dict:
    if not reference:
        raise ValueError("Transcription Ground Truth không được rỗng")
    ref_words, pred_words = reference.split(), prediction.split()
    return {
        "cer": edit_distance(list(reference), list(prediction)) / len(reference),
        "wer": edit_distance(ref_words, pred_words) / len(ref_words),
    }


def predicted_field(row: dict, field: str) -> object:
    if field != "canh_bao_qua_han" or field in row:
        return row.get(field)
    deadline = row.get("han_xu_ly")
    if not deadline:
        return False
    try:
        deadline_date = (deadline.date() if isinstance(deadline, datetime) else deadline
                         if isinstance(deadline, date) else date.fromisoformat(str(deadline)))
    except ValueError:
        return None
    return deadline_date < date.today() and not row.get("ket_qua_xu_ly")


def match_issues(truth: list[dict], predicted: list[dict],
                 threshold: float = 0.7) -> list[tuple[int, int, float]]:
    edges = []
    for gi, g in enumerate(truth):
        options = []
        for pi, p in enumerate(predicted):
            score = SequenceMatcher(None, normalized(g["mo_ta_van_de"]),
                                    normalized(p["mo_ta_van_de"])).ratio()
            if score >= threshold:
                options.append((pi, score))
        edges.append(sorted(options, key=lambda item: (-item[1], item[0])))

    assigned: dict[int, tuple[int, float]] = {}

    def augment(gi: int, seen: set[int]) -> bool:
        for pi, score in edges[gi]:
            if pi in seen:
                continue
            seen.add(pi)
            previous = assigned.get(pi)
            if previous is None or augment(previous[0], seen):
                assigned[pi] = (gi, score)
                return True
        return False

    for gi in sorted(range(len(truth)), key=lambda index: len(edges[index])):
        augment(gi, set())
    return [(gi, pi, score) for pi, (gi, score) in sorted(assigned.items())]


def evaluate_issues(truth: list[dict], predicted: list[dict], threshold: float = 0.7) -> dict:
    pairs = match_issues(truth, predicted, threshold)
    matched = len(pairs)
    precision = matched / len(predicted) if predicted else (1.0 if not truth else 0.0)
    recall = matched / len(truth) if truth else 1.0
    fields = {}
    for field in FIELDS:
        compared = [(normalized(truth[g].get(field)), normalized(predicted_field(predicted[p], field)))
                    for g, p, _ in pairs]
        labeled = [(g, p) for g, p in compared if g]
        fields[field] = {
            "labeled": len(labeled),
            "correct": sum(g == p for g, p in labeled),
            "accuracy": sum(g == p for g, p in labeled) / len(labeled) if labeled else None,
            "unexpected_when_truth_blank": sum(not g and bool(p) for g, p in compared),
        }
    identities = [(normalized(row.get("stt")), normalized(row.get("mo_ta_van_de")))
                  for row in predicted]
    return {
        "ground_truth_count": len(truth), "predicted_count": len(predicted),
        "matched": matched, "precision": precision, "recall": recall,
        "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
        "missing_issues": len(truth) - matched,
        "unmatched_predictions": len(predicted) - matched,
        "duplicate_predictions": len(identities) - len(set(identities)),
        "fields": fields,
        "matching_method": f"maximum-cardinality description similarity >= {threshold}; provisional",
        "hallucination": None, "incorrect_splitting_merging": None,
    }


def schema_quality(predicted: list[dict]) -> dict:
    required = set(ISSUE_FIELDS)
    allowed = required | {"canh_bao_qua_han", "source_locator"}
    valid = sum(required <= set(row) <= allowed and
                bool(normalized(row.get("mo_ta_van_de")))
                for row in predicted)
    filled = sum(bool(normalized(row.get(field))) for row in predicted for field in ISSUE_FIELDS)
    return {"valid_rows": valid, "total_rows": len(predicted),
            "validity": valid / len(predicted) if predicted else 1.0,
            "field_completeness": filled / (len(predicted) * len(ISSUE_FIELDS)) if predicted else None}


def excel_truth(sheet) -> list[dict]:
    headers = [sheet.cell(1, index).value for index in range(1, 21)]
    if tuple(headers) != EXPORT_HEADERS:
        raise ValueError("Ground Truth header khác hợp đồng A–T")
    return [dict(zip(FIELDS, row[:20])) for row in sheet.iter_rows(min_row=2, values_only=True)
            if any(value not in (None, "") for value in row[:20])]
