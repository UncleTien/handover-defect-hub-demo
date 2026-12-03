"""A deterministic stand-in for the provider, used by tests and by `generate_inline_suggestions.py --mock`.

It is NOT Gemini: it reads the same JSON the real prompt sends and answers with regular expressions and fixed templates, so the
pipeline (gate, batching, storage, verification, ghost text) can be exercised without cost. It produces `extracted` values and
`proposed` drafts for empty H/N.
Every result is stored with a model name starting `mock/` and the screen labels it as a simulation.
"""
import json
import re

import httpx

MOCK_MODEL = "mock/inline-demo"
_LONG_DATE = re.compile(r"((?:h[aạ]n(?:\s+ho[aà]n\s+th[aà]nh)?|tr[uư][ớo]c(?:\s+ng[aà]y)?|ch[aậ]m\s+nh[aấ]t)[^\d\n]{0,20}"
                        r"(\d{1,2})\s+th[aá]ng\s+(\d{1,2})\s+n[aă]m\s+(\d{4}))", re.IGNORECASE)
_BUDGET = re.compile(r"(kinh\s+ph[ií][^\d\n;]{0,30}(\d[\d.]*)\s*(tri[eệ]u|t[yỷ]|đ[oồ]ng)\b)", re.IGNORECASE)
_RESULT = re.compile(r"(K[eế]t\s+qu[aả]\s+th[uự]c\s+hi[eệ]n\s*[:\-]\s*([^\n;]+))", re.IGNORECASE)

# keyword in E -> draft for H. Only wording, no figure, no date, nothing "done".
_PROPOSALS = (
    (re.compile(r"cửa\s+thăm", re.IGNORECASE),
     "Kiểm tra hiện trạng, xác định vị trí cần bổ sung cửa thăm kỹ thuật và thống nhất phương án khắc phục với đơn vị phụ trách."),
    (re.compile(r"rò\s*rỉ|thấm|ngấm", re.IGNORECASE),
     "Kiểm tra vị trí rò rỉ hoặc thấm nước, xác định nguồn và phạm vi bị ảnh hưởng rồi thống nhất biện pháp chống thấm với nhà thầu."),
    (re.compile(r"nứt|võng|bong", re.IGNORECASE),
     "Khảo sát vị trí hư hỏng, xác định nguyên nhân và mức độ, sau đó thống nhất biện pháp sửa chữa với nhà thầu thi công."),
)
def lead_phrase(text: str) -> str:
    """First clause of the description, cut at a word boundary: a verbatim slice of the (flattened) text."""
    clause = re.split(r"[.;:\n]", text, maxsplit=1)[0].strip()
    clause = clause.split(",")[0].strip() if len(clause) > 70 else clause
    if len(clause) > 70:
        clause = clause[:70].rsplit(" ", 1)[0]
    return clause


def _proposal(description: str) -> tuple[str, str] | None:
    lead = lead_phrase(description)
    if not lead:
        return None
    for pattern, draft in _PROPOSALS:
        if pattern.search(description):
            return draft, lead
    return (f"Kiểm tra hiện trạng liên quan đến “{lead}”, xác định nguyên nhân và phạm vi cần xử lý, rồi thống nhất phương án khắc phục "
            "với đơn vị phụ trách."), lead


def _answer(payload: dict) -> list[dict]:
    items = []
    for issue in payload["issues"]:
        ref, description = issue["ref"], issue["E"]
        for letter in issue["empty"]:
            extracted = None
            for source in ("H", "E"):
                text = issue[source]
                if letter == "K" and (m := _LONG_DATE.search(text)):
                    extracted = (f"{int(m.group(2)):02d}/{int(m.group(3)):02d}/{m.group(4)}", source, m.group(1), "Ngày hoàn thành nêu rõ trong văn bản.")
                elif letter == "M" and (m := _BUDGET.search(text)):
                    unit = {"triệu": 10 ** 6, "tỷ": 10 ** 9}.get(m.group(3).lower(), 1)
                    extracted = (str(int(m.group(2).replace(".", "")) * unit), source, m.group(1), "Kinh phí nêu rõ trong văn bản.")
                elif letter == "N" and (m := _RESULT.search(text)):
                    extracted = (m.group(2).strip(" ."), source, m.group(1), "Kết quả nêu rõ trong văn bản.")
                if extracted:
                    break
            if extracted:
                value, source, quote, reason = extracted
                items.append({"ref": ref, "kind": "extracted", "field": letter, "value": value, "source_field": source,
                              "source_text": quote, "reason": reason})
            elif letter == "H":
                if proposal := _proposal(description):
                    draft, lead = proposal
                    items.append({"ref": ref, "kind": "proposed", "field": "H", "value": draft, "source_field": "E", "source_text": lead,
                                  "reason": "Bản nháp từ mô tả lỗi, cần BU xác nhận."})
            elif letter == "N" and (lead := lead_phrase(description)):
                items.append({"ref": ref, "kind": "proposed", "field": "N",
                              "value": f"Dự kiến kiểm tra lại tình trạng “{lead}” sau khi hoàn tất khắc phục và xác nhận kết quả nghiệm thu.",
                              "source_field": "E", "source_text": lead,
                              "reason": "Bản nháp bước kiểm tra tương lai, cần BU xác nhận."})
    return items


def mock_transport(calls: list | None = None) -> httpx.MockTransport:
    def respond(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        payload = json.loads(sent["messages"][1]["content"])
        if calls is not None:
            calls.append(payload)
        content = json.dumps({"items": _answer(payload)}, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                         "usage": {"prompt_tokens": 400 + 40 * len(payload["issues"]), "completion_tokens": 30, "cost": 0}})
    return httpx.MockTransport(respond)
