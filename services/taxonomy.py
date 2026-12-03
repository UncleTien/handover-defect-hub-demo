"""Closed topic taxonomy: types, validation and prompt rendering (Phase 3B foundation).

This module holds the *shape* of a taxonomy only. The approved list of topics is data supplied by the owner after
review (docs/evaluation/enrichment-taxonomy-review-2026-11-18.md); until then nothing here ships a production
taxonomy, and tests use a small fixture. Codes are stable and never reused; adding or splitting a topic means a
new `version`.

Topic codes look like "KT-01" so they cannot be mistaken for the A–T column letters used elsewhere in prompts.
"""
import json
import re
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Mapping

CODE = re.compile(r"[A-Z]{2,5}-\d{2}")


class TaxonomyError(ValueError):
    pass


@dataclass(frozen=True)
class Topic:
    code: str
    group: str
    label: str
    definition: str
    retired: bool = False
    applies_when: str = ""        # when this topic is the right one
    not_when: str = ""            # what looks similar but belongs elsewhere (names the other topic codes)


@dataclass(frozen=True)
class Taxonomy:
    version: str
    groups: Mapping[str, str]
    topics: Mapping[str, Topic]
    other_code: str = "KHAC"
    undetermined_code: str = "CXD"
    stages: Mapping[str, str] = field(default_factory=dict)   # activity_stage value -> meaning
    rules: tuple[str, ...] = ()
    medical_note: str = ""                                    # how medical_context may be filled

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise TaxonomyError("Taxonomy cần có phiên bản.")
        if self.other_code == self.undetermined_code:
            raise TaxonomyError("Mã Khác và Chưa xác định phải khác nhau.")
        for code, topic in self.topics.items():
            if code != topic.code or not CODE.fullmatch(code):
                raise TaxonomyError(f"Mã chủ đề không hợp lệ: {code}")
            if topic.group not in self.groups or not code.startswith(topic.group + "-"):
                raise TaxonomyError(f"Chủ đề {code} không thuộc nhóm {topic.group}")
            if code in (self.other_code, self.undetermined_code):
                raise TaxonomyError(f"Mã {code} dành cho nhãn đặc biệt")
        if len({t.label for t in self.topics.values()}) != len(self.topics):
            raise TaxonomyError("Hai chủ đề trùng tên.")
        if len({t.definition for t in self.topics.values()}) != len(self.topics):
            raise TaxonomyError("Hai chủ đề trùng định nghĩa.")

    @property
    def active_codes(self) -> frozenset[str]:
        return frozenset(code for code, topic in self.topics.items() if not topic.retired)

    @property
    def special_codes(self) -> frozenset[str]:
        return frozenset({self.other_code, self.undetermined_code})

    def group_of(self, code: str) -> str | None:
        topic = self.topics.get(code)
        return topic.group if topic else None

    def render_for_prompt(self) -> str:
        """Catalogue block of the prompt, from the same data the validator uses (one source of truth)."""
        lines = []
        for group, name in self.groups.items():
            lines.append(f"{group} · {name}")
            for t in self.topics.values():
                if t.group == group and not t.retired:
                    lines.append(f"  {t.code} {t.label}: {t.definition}")
                    if t.applies_when:
                        lines.append(f"      Dùng khi: {t.applies_when}")
                    if t.not_when:
                        lines.append(f"      Không dùng khi: {t.not_when}")
        lines.append(f"{self.other_code}: nội dung rõ nhưng không có chủ đề phù hợp (kèm suggested_topic_text).")
        lines.append(f"{self.undetermined_code}: không đủ thông tin để phân loại.")
        lines.extend(self.rules)
        return "\n".join(lines)

    @classmethod
    def from_mapping(cls, data: Mapping, version: str | None = None) -> "Taxonomy":
        """Build from the JSON shape of the taxonomy draft (groups, topics, special, metadata, rules)."""
        special = list(data.get("special", {"KHAC": {}, "CXD": {}}))
        stages = {k: v for k, v in data.get("metadata", {}).get("activity_stage", {}).get("values", {}).items()}
        topics = {code: Topic(code, t["group"], t["label"], t["definition"], bool(t.get("retired", False)),
                              t.get("applies_when", ""), t.get("not_when", ""))
                  for code, t in data["topics"].items()}
        return cls(version or data["version"], dict(data["groups"]), topics, special[0], special[1], stages, tuple(data.get("rules", ())),
                   data.get("metadata", {}).get("medical_context", {}).get("rule", ""))

    def canonical(self) -> dict:
        """Every field that defines the taxonomy, in a deterministic shape (the thing that is frozen and hashed)."""
        return {
            "version": self.version, "groups": dict(self.groups),
            "topics": {code: {"group": t.group, "label": t.label, "definition": t.definition, "retired": t.retired,
                              "applies_when": t.applies_when, "not_when": t.not_when} for code, t in sorted(self.topics.items())},
            "other_code": self.other_code, "undetermined_code": self.undetermined_code,
            "stages": dict(self.stages), "rules": list(self.rules), "medical_note": self.medical_note,
        }

    def sha256(self) -> str:
        return sha256(json.dumps(self.canonical(), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
