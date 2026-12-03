"""Local, document-scoped masking for outbound LLM payloads."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any


EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![\w.-])")
MOBILE = re.compile(r"(?<!\d)(?:\+84|0)(?:3|5|7|8|9)(?:[ .-]?\d){8}(?!\d)")
PERSON_ID = re.compile(
    r"(?i)\b(?:CCCD|CMND|căn\s+cước(?:\s+công\s+dân)?|mã\s+định\s+danh)\s*[:#-]?\s*(\d(?:[ .-]?\d){8}(?:[ .-]?\d{3})?)"
)
NAME_TOKEN = r"[A-ZÀ-ỸĐ][A-Za-zÀ-ỹĐđ]*(?:[-'][A-ZÀ-ỸĐA-Za-zÀ-ỹĐđ]+)?"
PERSON = re.compile(
    rf"(?i:\b(?:người\s+(?:phụ\s+trách|nghiệm\s+thu)|họ\s+(?:và\s+)?tên|ông|bà)\s*[:#-]?\s*)"
    rf"({NAME_TOKEN}(?:\s+{NAME_TOKEN}){{1,5}})"
)
PLACEHOLDER = re.compile(r"\[HANDOVER_([A-Z]+)_(\d{3})\]")
PLACEHOLDER_CANDIDATE = re.compile(
    r"\[?HANDOVER_[A-Z]+_\d{1,}(?=\]|\s|$)\]?", re.IGNORECASE
)


class SensitiveDataError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class ProtectedPayload:
    body: Any
    _owner: object


class MaskingSession:
    """One in-memory placeholder dictionary shared by every chunk of a document/run."""

    def __init__(self, configured_terms: tuple[str, ...] = ()) -> None:
        cleaned = {term.strip() for term in configured_terms if isinstance(term, str) and term.strip()}
        self._terms = tuple(sorted(cleaned, key=len, reverse=True))
        self._original_to_placeholder: dict[tuple[str, str], str] = {}
        self._placeholder_to_original: dict[str, str] = {}
        self._counts: dict[str, int] = {}
        self._owner = object()

    def _placeholder(self, kind: str, original: str) -> str:
        key = (kind, original)
        if key not in self._original_to_placeholder:
            number = self._counts.get(kind, 0) + 1
            self._counts[kind] = number
            placeholder = f"[HANDOVER_{kind}_{number:03d}]"
            self._original_to_placeholder[key] = placeholder
            self._placeholder_to_original[placeholder] = original
        return self._original_to_placeholder[key]

    def _replace_pattern(self, text: str, pattern: re.Pattern, kind: str, group: int = 0) -> str:
        return pattern.sub(
            lambda match: match.group(0).replace(
                match.group(group), self._placeholder(kind, match.group(group)), 1
            ),
            text,
        )

    def mask_text(self, text: str) -> str:
        masked = text
        for term in self._terms:
            masked = re.sub(re.escape(term), lambda m: self._placeholder("TERM", m.group(0)), masked, flags=re.IGNORECASE)
        masked = self._replace_pattern(masked, EMAIL, "EMAIL")
        masked = self._replace_pattern(masked, MOBILE, "PHONE")
        masked = self._replace_pattern(masked, PERSON_ID, "ID", 1)
        return self._replace_pattern(masked, PERSON, "PERSON", 1)

    def _mask_value(self, value):
        if isinstance(value, str):
            return self.mask_text(value)
        if isinstance(value, dict):
            return {key: self._mask_value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._mask_value(item) for item in value]
        if isinstance(value, tuple):
            return [self._mask_value(item) for item in value]
        return value

    def protect(self, body: Any) -> ProtectedPayload:
        protected = ProtectedPayload(self._mask_value(body), self._owner)
        self.assert_safe(protected)
        return protected

    def _strings(self, value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for key, item in value.items():
                yield from self._strings(key)
                yield from self._strings(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                yield from self._strings(item)

    def assert_safe(self, protected: ProtectedPayload) -> None:
        if not isinstance(protected, ProtectedPayload) or protected._owner is not self._owner:
            raise SensitiveDataError("payload_masking_required")
        for text in self._strings(protected.body):
            remasked = self.mask_text(text)
            if remasked != text:
                raise SensitiveDataError("unsafe_outbound_payload")
            for candidate in PLACEHOLDER_CANDIDATE.findall(text):
                if candidate not in self._placeholder_to_original:
                    raise SensitiveDataError("sensitive_placeholder_unresolved")

    def restore_text(self, text: str) -> str:
        restored = PLACEHOLDER.sub(
            lambda match: self._placeholder_to_original.get(match.group(0), match.group(0)), text
        )
        if PLACEHOLDER_CANDIDATE.search(restored):
            raise SensitiveDataError("sensitive_placeholder_unresolved")
        return restored


def session_for(settings) -> MaskingSession | None:
    """`off` is useful only with an offline mock; llm_client blocks it on real transport."""
    if getattr(settings, "sensitive_data_mode", "enforce") == "off":
        return None
    return MaskingSession(getattr(settings, "sensitive_mask_terms", ()))


def redact_sensitive_text(text: str, configured_terms: tuple[str, ...] = ()) -> str:
    """Best-effort log scrubber using the same local configured terms as outbound masking."""
    session = MaskingSession(configured_terms)
    masked = session.mask_text(text)
    return PLACEHOLDER.sub("[REDACTED_SENSITIVE]", masked)
