"""Parser options (feature flags) carried through one `parse_pdf` call with a ContextVar.

Why a ContextVar and not a module global: `services/batch_worker.py` runs batches in a ThreadPoolExecutor, so two documents can be parsed at the same time in different
modes. The mode is passed to `parse_pdf(..., options=...)` as an ordinary argument, set for the duration of that call inside the thread that runs it, and always restored in
a `finally`, so it cannot outlive the call, cannot leak to another thread, and does not depend on a context being copied across a thread boundary.

Modes
    legacy  the parser as it was before the C.1 integration (default)
    v2      the frozen C.1 grid detection (two-pass rules, multi-page continuation); everything else is the legacy parser

`stt_recovery` (experiment E1, off) is NOT reachable from `Settings` or from the processing pipeline in this phase: it can only be switched on by calling
`parse_pdf(options=ParserOptions(stt_recovery=True))` from tests or offline benchmarks, because the review screen cannot yet make a BU confirm an inferred STT.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

LEGACY, V2 = "legacy", "v2"
MODES = (LEGACY, V2)


class ParserOptionError(ValueError):
    """An unknown parser mode or option value. Never replaced by a silent default."""


@dataclass(frozen=True)
class ParserOptions:
    mode: str = LEGACY
    stt_recovery: bool = False

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ParserOptionError(f"Chế độ Parser không hợp lệ: {self.mode!r}; chỉ chấp nhận {' hoặc '.join(MODES)}.")
        if not isinstance(self.stt_recovery, bool):
            raise ParserOptionError("stt_recovery phải là True hoặc False.")

    @property
    def is_v2(self) -> bool:
        return self.mode == V2


def parse_mode(value: str | None) -> str:
    """Mode from a configuration string: missing or blank means legacy; anything else must be exactly a known mode (case and surrounding spaces are ignored)."""
    if value is None or not value.strip():
        return LEGACY
    mode = value.strip().lower()
    if mode not in MODES:
        raise ParserOptionError(f"PDF_PARSER_MODE phải là {' hoặc '.join(MODES)} (nhận được {value.strip()!r}).")
    return mode


_CURRENT: ContextVar[ParserOptions] = ContextVar("handover_parser_options", default=ParserOptions())


def current() -> ParserOptions:
    return _CURRENT.get()


@contextmanager
def use(options: ParserOptions | None):
    """Make `options` current for the body; `None` means the legacy parser. The previous value is always restored, also when the body raises."""
    token = _CURRENT.set(options if options is not None else ParserOptions())
    try:
        yield _CURRENT.get()
    finally:
        _CURRENT.reset(token)


def parser_version(options: ParserOptions | None = None, base: str = "pdf-parser-v8") -> str:
    """Version string stored for provenance. Legacy keeps the historical string so earlier checkpoints and reports stay comparable."""
    options = options if options is not None else ParserOptions()
    # "+ocr-scale": since D.6 the v2 path also reads scanned text at the size the embedded scan supports (parsers/ocr_grid.py ocr_scale); text read before that carries the string without it.
    return base + ("+grid-v2+ocr-scale" if options.is_v2 else "") + ("+stt-recovery" if options.stt_recovery else "")
