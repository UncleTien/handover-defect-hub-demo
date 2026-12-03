"""Normalize lookup and display text without changing stored source values."""

import re
import unicodedata


def display_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split())


def search_text(value: object) -> str:
    decomposed = unicodedata.normalize("NFD", str(value).lower().replace("đ", "d"))
    return " ".join("".join(char for char in decomposed
                            if not unicodedata.combining(char)).split())


def stt_kind(query: str) -> str | None:
    if re.fullmatch(r"[0-9]+", query):
        return "report"
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", query):
        return "source"
    return None
