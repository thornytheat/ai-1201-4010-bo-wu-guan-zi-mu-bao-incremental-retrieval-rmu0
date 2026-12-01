"""Same-name grouping for the pre-exhibition verification checklist."""
from __future__ import annotations

import re
from unicodedata import normalize

from ..domain import tokens

_WS = re.compile(r"\s+")


def normalized_name(label: str) -> str:
    """Stable identity of a candidate's displayed name.

    Unicode NFKC folding plus case folding keeps full-width forms, composed
    marks and emoji-free titles comparable while remaining deterministic.
    """
    folded = normalize("NFKC", label or "").casefold()
    return _WS.sub(" ", folded).strip()


def name_terms(label: str) -> tuple[str, ...]:
    return tuple(span.text for span in tokens(label or ""))


def same_name(left: str, right: str) -> bool:
    return normalized_name(left) == normalized_name(right) and bool(normalized_name(left))
