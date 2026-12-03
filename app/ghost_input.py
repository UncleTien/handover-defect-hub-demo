"""Text field with ghost-text suggestion that the BU accepts with Tab (Streamlit has no such widget).

A small bidirectional component (plain HTML, no build step, see components/ghost_input/index.html). The suggestion is
drawn behind an empty field in a pale colour (`kind` "extracted": a value the document states; "proposed": an italic AI
draft; "status": information that cannot be accepted); Tab inserts eligible suggestions, Esc hides them, and typing
replaces them. The component only sends the
field's text back after the BU accepts it or leaves the field; the caller stores it as a draft like any other edit, so
nothing reaches the database before the BU saves or approves the issue.
"""
from pathlib import Path

import streamlit.components.v1 as components

_component = components.declare_component("handover_ghost_input", path=str(Path(__file__).with_name("components") / "ghost_input"))


def ghost_input(label: str, *, value: str, suggestion: str, key: str, kind: str = "extracted",
                accept_enabled: bool = True, multiline: bool = False, on_change=None, placeholder: str = "") -> dict | None:
    """Render the field. Returns the latest `{"value", "action": "accepted"|"typed", "nonce"}` the BU produced, or None."""
    return _component(label=label, value=value, suggestion=suggestion, kind=kind, accept_enabled=accept_enabled,
                      multiline=multiline, placeholder=placeholder, ref=key, key=key, on_change=on_change, default=None)
