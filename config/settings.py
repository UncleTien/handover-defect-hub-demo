import json
import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from parsers.options import ParserOptionError, ParserOptions, parse_mode


class ConfigurationError(ValueError):
    pass


def database_url() -> str:
    load_dotenv()
    try:
        url = make_url(os.getenv("DATABASE_URL", ""))
    except ArgumentError:
        raise ConfigurationError("Cần cấu hình DATABASE_URL hợp lệ.") from None
    if url.drivername not in {"postgresql", "postgresql+psycopg2"}:
        raise ConfigurationError("DATABASE_URL phải dùng PostgreSQL với psycopg2.")
    return url.render_as_string(hide_password=False)


DEMO_DATABASE_PREFIX = "handover_demo"


def analytics_demo_url() -> str | None:
    """URL of the synthetic Demo database for the Analytics page, or None when Demo mode is not configured.

    The Demo database must be a different database from the real one and its name must start with `handover_demo`,
    so a typo can never point Demo mode (or its seed script) at `handover`.
    """
    load_dotenv()
    raw = os.getenv("ANALYTICS_DEMO_DATABASE_URL", "").strip()
    if not raw:
        return None
    try:
        demo = make_url(raw)
    except ArgumentError:
        raise ConfigurationError("ANALYTICS_DEMO_DATABASE_URL không hợp lệ.") from None
    if demo.drivername not in {"postgresql", "postgresql+psycopg2"}:
        raise ConfigurationError("ANALYTICS_DEMO_DATABASE_URL phải dùng PostgreSQL với psycopg2.")
    if not (demo.database or "").startswith(DEMO_DATABASE_PREFIX):
        raise ConfigurationError(f"Cơ sở dữ liệu Demo phải có tên bắt đầu bằng {DEMO_DATABASE_PREFIX}.")
    try:
        real = make_url(os.getenv("DATABASE_URL", ""))
    except ArgumentError:
        real = None
    if real is not None and (demo.host, demo.port, demo.database) == (real.host, real.port, real.database):
        raise ConfigurationError("Cơ sở dữ liệu Demo không được trùng cơ sở dữ liệu thật.")
    return demo.render_as_string(hide_password=False)


def positive_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = 0
    if value <= 0:
        raise ConfigurationError(f"{name} phải là số nguyên dương.")
    return value


AI_TIMEOUT_MAX = 120


def ai_timeout() -> int:
    """Timeout of the optional AI features; the Mapping pipeline keeps OPENROUTER_TIMEOUT_SECONDS."""
    value = positive_int("AI_ASSIST_TIMEOUT_SECONDS", 60)
    if value > AI_TIMEOUT_MAX:
        raise ConfigurationError(f"AI_ASSIST_TIMEOUT_SECONDS không được vượt quá {AI_TIMEOUT_MAX}.")
    return value


def positive_decimal(name: str, default: str) -> Decimal:
    try:
        value = Decimal(os.getenv(name, default))
    except InvalidOperation:
        value = Decimal(0)
    if not value.is_finite() or value <= 0:
        raise ConfigurationError(f"{name} phải là số dương.")
    return value


def bounded_int(name: str, default: int, low: int, high: int) -> int:
    value = positive_int(name, default)
    if not low <= value <= high:
        raise ConfigurationError(f"{name} phải từ {low} đến {high}.")
    return value


def sensitive_data_settings() -> tuple[str, tuple[str, ...]]:
    mode = os.getenv("SENSITIVE_DATA_MODE", "enforce").strip().lower()
    if mode not in {"enforce", "off"}:
        raise ConfigurationError("SENSITIVE_DATA_MODE phải là enforce hoặc off.")
    raw = os.getenv("SENSITIVE_MASK_TERMS_JSON", "[]").strip() or "[]"
    try:
        terms = json.loads(raw)
    except json.JSONDecodeError:
        raise ConfigurationError("SENSITIVE_MASK_TERMS_JSON phải là mảng JSON các chuỗi.") from None
    if not isinstance(terms, list) or not all(isinstance(term, str) and term.strip() for term in terms):
        raise ConfigurationError("SENSITIVE_MASK_TERMS_JSON phải là mảng JSON các chuỗi không rỗng.")
    return mode, tuple(term.strip() for term in terms)


@dataclass(frozen=True)
class EnrichLimits:
    """Limits of the AI enrichment run (Phase 3B). Separate from the Mapping pipeline and from the review assistant.

    `allow_send` is off by default: nothing may be sent to the provider until the owner switches it on for an
    approved trial. Prices are what the budget gate assumes; they are inferred from observed OpenRouter costs
    (matching 10 real requests exactly) and are not read from a price list, so the owner can override them.
    """
    timeout: int
    batch_size: int
    max_issues_per_run: int
    max_output_tokens: int
    max_attempts: int
    budget_usd: Decimal
    price_in_per_m: Decimal
    price_out_per_m: Decimal
    chars_per_token: Decimal
    allow_send: bool


def enrich_limits() -> EnrichLimits:
    return EnrichLimits(
        timeout=bounded_int("AI_ENRICH_TIMEOUT_SECONDS", 90, 1, AI_TIMEOUT_MAX),
        batch_size=bounded_int("AI_ENRICH_BATCH_SIZE", 5, 1, 20),
        max_issues_per_run=bounded_int("AI_ENRICH_MAX_ISSUES_PER_RUN", 30, 1, 200),
        max_output_tokens=bounded_int("AI_ENRICH_MAX_OUTPUT_TOKENS", 4096, 256, 32000),
        max_attempts=bounded_int("AI_ENRICH_MAX_ATTEMPTS", 1, 1, 2),
        budget_usd=positive_decimal("AI_ENRICH_RUN_BUDGET_USD", "0.03"),
        price_in_per_m=positive_decimal("AI_ENRICH_PRICE_IN_USD_PER_M", "0.75"),
        price_out_per_m=positive_decimal("AI_ENRICH_PRICE_OUT_USD_PER_M", "3.75"),
        chars_per_token=positive_decimal("AI_ENRICH_CHARS_PER_TOKEN", "2.5"),
        allow_send=os.getenv("AI_ENRICH_ALLOW_SEND", "0").strip() == "1",
    )


@dataclass(frozen=True)
class InlineLimits:
    """Limits of the optional AI tier of the inline field suggestions (services/inline_ai.py).

    `allow_send` is off by default: nothing may be sent to the provider until the owner approves a run. The screen never
    calls the provider; a run is started on purpose from scripts/generate_inline_suggestions.py. Prices are the same
    assumptions as the enrichment budget gate (AI_ENRICH_PRICE_*), not a price list.
    """
    allow_send: bool
    timeout: int
    batch_size: int
    max_issues_per_run: int
    max_output_tokens: int
    budget_usd: Decimal
    price_in_per_m: Decimal
    price_out_per_m: Decimal
    chars_per_token: Decimal


def inline_limits() -> InlineLimits:
    return InlineLimits(
        allow_send=os.getenv("AI_INLINE_ALLOW_SEND", "0").strip() == "1",
        timeout=bounded_int("AI_INLINE_TIMEOUT_SECONDS", 90, 1, AI_TIMEOUT_MAX),
        batch_size=bounded_int("AI_INLINE_BATCH_SIZE", 10, 1, 20),
        max_issues_per_run=bounded_int("AI_INLINE_MAX_ISSUES_PER_RUN", 40, 1, 200),
        max_output_tokens=bounded_int("AI_INLINE_MAX_OUTPUT_TOKENS", 2048, 256, 32000),
        budget_usd=positive_decimal("AI_INLINE_RUN_BUDGET_USD", "0.06"),
        price_in_per_m=positive_decimal("AI_ENRICH_PRICE_IN_USD_PER_M", "0.75"),
        price_out_per_m=positive_decimal("AI_ENRICH_PRICE_OUT_USD_PER_M", "3.75"),
        chars_per_token=positive_decimal("AI_ENRICH_CHARS_PER_TOKEN", "2.5"),
    )


@dataclass(frozen=True)
class Settings:
    upload_dir: Path
    max_file_size: int
    model_id: str
    api_key: str = field(repr=False)
    timeout: int
    chunk_rows: int
    cost_report: Path
    pdf_diagnostics: str = "off"
    ai_timeout: int = 60
    pdf_parser_mode: str = "legacy"       # PDF_PARSER_MODE: legacy (default) or v2 (C.1 grid detection); E1 STT recovery is not configurable (see parsers/options.py)
    skip_non_issue_chunks: bool = True    # SKIP_NON_ISSUE_CHUNKS (default on): do not send cover/signature blocks to the model when the document already has an issue table (see services/pdf_extraction_agent.is_non_issue_block)

    sensitive_data_mode: str = "enforce"
    sensitive_mask_terms: tuple[str, ...] = ()

    @classmethod
    def load(cls) -> "Settings":
        load_dotenv()
        diagnostics = os.getenv("PDF_DIAGNOSTICS", "off").strip().lower()
        if diagnostics not in {"off", "metadata", "raw"}:
            raise ConfigurationError("PDF_DIAGNOSTICS phải là off, metadata hoặc raw.")
        try:
            parser_mode = parse_mode(os.getenv("PDF_PARSER_MODE"))        # missing or blank = legacy; an unknown value is an error, never a silent default
        except ParserOptionError as exc:
            raise ConfigurationError(str(exc)) from None
        raw_skip = os.getenv("SKIP_NON_ISSUE_CHUNKS", "true").strip().lower()
        if raw_skip not in {"true", "false", "1", "0", "yes", "no", ""}:
            raise ConfigurationError("SKIP_NON_ISSUE_CHUNKS phải là true hoặc false.")
        skip_flag = raw_skip not in {"false", "0", "no"}
        sensitive_mode, sensitive_terms = sensitive_data_settings()
        return cls(
            Path(os.getenv("UPLOAD_DIR", "./uploads")).resolve(),
            positive_int("MAX_FILE_SIZE_MB", 50) * 1024 * 1024,
            os.getenv("MODEL_ID", "").strip(),
            os.getenv("OPENROUTER_API_KEY", "").strip(),
            positive_int("OPENROUTER_TIMEOUT_SECONDS", 30),
            positive_int("MAX_ROWS_PER_CHUNK", 50),
            Path(os.getenv("COST_REPORT_PATH", "./logs/cost_report.md")),
            diagnostics,
            ai_timeout(),
            parser_mode,
            skip_flag,
            sensitive_mode,
            sensitive_terms,
        )

    def parser_options(self) -> ParserOptions:
        """Options handed to `parse_pdf` by the processing pipeline. STT recovery is deliberately never switched on from here."""
        try:
            return ParserOptions(mode=self.pdf_parser_mode)
        except ParserOptionError as exc:
            raise ConfigurationError(str(exc)) from None

    def require_llm(self) -> None:
        if not self.api_key or not self.model_id:
            raise ConfigurationError("Cần cấu hình OPENROUTER_API_KEY và MODEL_ID.")
