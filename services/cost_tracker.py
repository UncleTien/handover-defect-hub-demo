from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import fcntl
import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import Date, cast, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from models import CostEvent

LOGGER = logging.getLogger(__name__)


def format_report_entry(
    now: datetime, batch_id: UUID, model: str, counts: list[int | None],
    amount: Decimal | None, total: Decimal | None,
) -> str:
    """Format a cost entry without document names or document content."""
    timestamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    cost = f"{amount:.8f}" if amount is not None else "N/A"
    cumulative = f"{total:.8f}" if total is not None else "N/A"
    return (
        f"## {timestamp}\n- Batch: {batch_id}\n- Model: {model}\n"
        f"- Tokens in: {counts[0]} | Tokens out: {counts[1]}\n"
        f"- Estimated cost: ${cost}\n- Cumulative total: ${cumulative}\n---\n"
    )


def usage_numbers(usage) -> tuple[int | None, int | None, Decimal | None]:
    """Token counts and USD cost from an OpenRouter usage block; anything invalid becomes None."""
    usage = usage if isinstance(usage, dict) else {}
    counts = [
        value if type(value) is int and 0 <= value < 2 ** 63 else None
        for value in (usage.get("prompt_tokens"), usage.get("completion_tokens"))
    ]
    try:
        amount = Decimal(str(usage.get("cost")))
        if not amount.is_finite() or not 0 <= amount < 10000:
            amount = None
    except InvalidOperation:
        amount = None
    return counts[0], counts[1], amount


def record_cost(
    sessions: sessionmaker[Session], path: Path, batch_id: UUID, model: str, usage: dict, filename: str,
    task_type: str = "pdf_extraction",
) -> None:
    del filename  # Kept in the public signature for compatibility; never persist document names.
    *counts, amount = usage_numbers(usage)

    now = datetime.now(timezone.utc)
    try:
        with sessions.begin() as session:
            event = CostEvent(
                batch_id=batch_id, provider="openrouter", model=model,
                input_tokens=counts[0], output_tokens=counts[1], cost_usd=amount,
                task_type=task_type,
            )
            session.add(event)
            session.flush()
            day = cast(func.timezone("UTC", CostEvent.created_at), Date)
            total = session.scalar(select(func.sum(CostEvent.cost_usd)).where(day == now.date()))
    except SQLAlchemyError:
        LOGGER.warning("batch_id=%s cost_event_write_failed", batch_id)
        return

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as report:
            fcntl.flock(report, fcntl.LOCK_EX)
            report.write(format_report_entry(now, batch_id, model, counts, amount, total))
            report.flush()
    except OSError:
        LOGGER.warning("batch_id=%s cost_report_append_failed", batch_id)
