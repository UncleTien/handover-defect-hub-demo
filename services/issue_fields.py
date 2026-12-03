from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import Boolean, Date, Integer, Numeric, String, and_, case, cast, func, or_, select
from sqlalchemy.orm import aliased

from models import Issue, ReviewEvent

ISSUE_FIELDS = tuple(column.name for column in Issue.__table__.c if column.name not in {
    "id", "batch_id", "project_id", "needs_review", "review_status",
    "source_locator", "created_at", "updated_at",
})
MISSING_DESCRIPTION = "[Chưa có thông tin]"
REJECT_REASON_KEY = "reject_reason"      # key inside review_events.changes of a rejection (no schema change)
MAX_REJECT_REASON = 500


OVERDUE_KEY = "canh_bao_qua_han"        # key inside review_events.changes of a BU adjustment of column L (no schema change)
STT_MAX = 99999
OVERDUE, NOT_OVERDUE, UNDETERMINED = "overdue", "clear", "undetermined"


def overdue_expression():
    """Column L by the BRD rule alone (K before today and N blank). Never reads a BU adjustment: see `effective_overdue_expression`."""
    return and_(
        Issue.han_xu_ly.is_not(None), Issue.han_xu_ly < func.current_date(),
        or_(Issue.ket_qua_xu_ly.is_(None), Issue.ket_qua_xu_ly == ""),
    )


def result_blank(result) -> bool:
    """Column N is blank for the overdue rule only when it is NULL or the empty string (same test as `overdue_expression`)."""
    return result is None or result == ""


def rule_overdue(deadline: date | None, result, today: date) -> bool:
    """`overdue_expression()` for one record in Python (the Review screen shows it before the draft is saved)."""
    return deadline is not None and deadline < today and result_blank(result)


def overdue_state(deadline: date | None, result, today: date) -> str:
    """OVERDUE, NOT_OVERDUE or UNDETERMINED. "No warning" is not "handled": without a deadline (K) nothing can be said either way."""
    if deadline is None:
        return UNDETERMINED
    return OVERDUE if rule_overdue(deadline, result, today) else NOT_OVERDUE


OVERDUE_LABEL = {OVERDUE: "Có cảnh báo quá hạn", NOT_OVERDUE: "Chưa có cảnh báo quá hạn",
                 UNDETERMINED: "Chưa đủ căn cứ để xác định quá hạn"}


def overdue_basis(deadline: date | None, result, today: date) -> str:
    """The K / N facts behind the rule's answer, in words. It never says the issue was handled or fixed: N is only text."""
    if deadline is None:
        return "Chưa có hạn xử lý (K). Không có cảnh báo không có nghĩa là lỗi đã được xử lý."
    when = f"Hạn xử lý {deadline:%d/%m/%Y}"
    if deadline >= today:
        return f"{when} chưa đến."
    if result_blank(result):
        return f"{when} đã qua và cột Kết quả xử lý (N) chưa ghi."
    return f"{when} đã qua; cột N đã có nội dung (hệ thống không đánh giá nội dung đó có phải kết quả thực tế)."


def overdue_override_entry(system: bool, override: bool, reason: str, deadline: date | None, result) -> dict:
    """What a BU adjustment of L stores in `review_events.changes[OVERDUE_KEY]`. The K/N it was made against are part of the record, so
    the adjustment stops applying by itself when either changes afterwards."""
    return {"system": system, "override": override, "reason": reason,
            "han_xu_ly": deadline.isoformat() if deadline else None, "ket_qua_trong": result_blank(result)}


def override_value_expression():
    """'true' / 'false' when the latest BU adjustment of L of the issue still applies to its current K and N, else NULL."""
    event = aliased(ReviewEvent)
    entry = event.changes[OVERDUE_KEY]
    fresh = and_(entry["han_xu_ly"].astext.is_not_distinct_from(cast(Issue.han_xu_ly, String)),
                 cast(entry["ket_qua_trong"].astext, Boolean) == or_(Issue.ket_qua_xu_ly.is_(None), Issue.ket_qua_xu_ly == ""))
    return (select(case((fresh, entry["override"].astext), else_=None))
            .where(event.issue_id == Issue.id, event.changes.has_key(OVERDUE_KEY))
            .order_by(event.created_at.desc(), event.id.desc()).limit(1).correlate(Issue).scalar_subquery())


def effective_overdue_expression():
    """Column L as the report, Excel and dashboard show it: the rule, unless a BU adjustment (reason, actor and time kept in the audit
    event) still applies to the current K and N."""
    value = override_value_expression()
    return case((value == "true", True), (value == "false", False), else_=overdue_expression())


def overridden_expression():
    """True for an issue whose column L is the BU's adjustment, not the rule's result."""
    return override_value_expression().is_not(None)


def normalize_value(field: str, value):
    column = Issue.__table__.c[field]
    if value is None or isinstance(value, str) and not value.strip():
        return False if isinstance(column.type, Boolean) else None
    try:
        if isinstance(column.type, Boolean):
            if type(value) is bool:
                return value
        elif isinstance(column.type, Integer):
            if isinstance(value, str) and value.isascii() and value.isdigit():
                value = int(value)
            if type(value) is int and -(2 ** 31) <= value < 2 ** 31:
                return value
        elif isinstance(column.type, Date):
            if isinstance(value, datetime):
                return value.date()
            if isinstance(value, date):
                return value
            if isinstance(value, str) and len(value) == 10:
                return date.fromisoformat(value)
        elif isinstance(column.type, Numeric):
            amount = Decimal(str(value))
            if amount.is_finite() and abs(amount) < 10 ** 16 and amount == amount.quantize(Decimal("0.01")):
                return amount
        elif isinstance(value, str) and "\x00" not in value:
            return value
    except (InvalidOperation, ValueError):
        pass
    raise ValueError(f"Giá trị không hợp lệ cho {field}.")
