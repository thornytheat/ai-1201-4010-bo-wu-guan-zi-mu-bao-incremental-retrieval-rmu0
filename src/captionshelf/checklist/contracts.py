"""Request contracts for the multi-film pre-exhibition checklist.

A checklist request carries several film clues in one retrieval envelope and a
single finite capacity.  Field aliases are accepted so callers using the
archive vocabulary (``archive_no`` / ``archive_id`` / ``record_id`` ...) and
the generic order vocabulary (``order_no`` / ``order_id`` ...) all bind to the
same contract.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..domain import InputError, integer, object_value, rows, wording
from ..projection_query.contracts import operating_context

ORDER_NO_FIELDS = (
    "order_no", "order_id", "order", "checklist_id", "list_id",
    "checklist_no", "idempotency_key", "request_no",
)
FILMS_FIELDS = ("films", "clues", "film_clues", "queries", "items")
ARCHIVE_NO_FIELDS = (
    "archive_no", "archive_id", "archive_number", "archive_ref",
    "subtitle_archive_no", "subtitle_archive", "record_id", "record_ref",
    "archive",
)
CAPACITY_FIELDS = ("capacity", "checklist_limit", "slots", "limit")

DEFAULT_CAPACITY = 6
MAX_CAPACITY = 100
MAX_FILMS = 30
DEFAULT_CLUE_LIMIT = 8
MAX_CLUE_LIMIT = 20


def _first_string(raw: dict[str, Any], fields: tuple[str, ...], label: str, ceiling: int = 120) -> str:
    for field in fields:
        if field in raw and raw[field] is not None:
            value = wording(raw[field], f"{label}.{field}", ceiling)
            if value:
                return value
    return ""


@dataclass(frozen=True)
class AllocationPolicy:
    """Trade-off policy for tight checklist slots.

    ``same_name_extra_cap`` bounds how many extra same-name candidates one
    film may keep *inside* the checklist after its primary slot.  Coverage
    slots for every qualifying film are always assigned first.
    ``same_name_first`` decides whether spare slots favour same-name
    disambiguation candidates over differently named extras.
    """

    same_name_extra_cap: int = 1
    same_name_first: bool = True
    coverage_order: str = "request"

    @classmethod
    def parse(cls, raw: Any) -> "AllocationPolicy":
        if raw is None:
            return cls()
        section = object_value(raw, "policy")
        cap = integer(section.get("same_name_extra_cap",
                                   section.get("same_name_slots", 1)),
                      "same_name_extra_cap", 0, 10)
        first = section.get("same_name_first", section.get("same_name_priority", True))
        if not isinstance(first, bool):
            raise InputError("policy.same_name_first: expected boolean")
        order = wording(section.get("coverage_order", "request"), "coverage_order", 24)
        if order not in ("request", "priority"):
            raise InputError("policy.coverage_order: expected 'request' or 'priority'")
        return cls(same_name_extra_cap=cap, same_name_first=first, coverage_order=order)

    def echo(self) -> dict[str, Any]:
        return {"same_name_extra_cap": self.same_name_extra_cap,
                "same_name_first": self.same_name_first,
                "coverage_order": self.coverage_order}


@dataclass(frozen=True)
class ClueRequest:
    index: int
    clue_id: str
    text: str
    archive_no: str
    priority: int
    limit: int
    context: dict[str, Any]


@dataclass(frozen=True)
class ChecklistRequest:
    order_no: str
    at: int | None
    capacity: int
    context: dict[str, Any]
    policy: AllocationPolicy
    films: tuple[ClueRequest, ...]
    source: dict[str, Any]


def parse_checklist(body: Any) -> ChecklistRequest:
    envelope = object_value(body, "checklist request")

    order_no = _first_string(envelope, ORDER_NO_FIELDS, "order")
    if not order_no:
        # Deterministic server-side单号 for clients that omit one: the same
        # envelope from the same actor therefore retries to the same order.
        from ..domain import fingerprint
        order_no = "CL-" + fingerprint(envelope)[:20]

    at_value = envelope.get("at")
    at = integer(at_value, "at") if at_value is not None else None

    capacity_raw = None
    for field in CAPACITY_FIELDS:
        if field in envelope and envelope[field] is not None:
            capacity_raw = envelope[field]
            break
    capacity = integer(capacity_raw if capacity_raw is not None else DEFAULT_CAPACITY,
                       "capacity", 1, MAX_CAPACITY)

    context = object_value(envelope.get("context", {}), "context")
    # Validate the shared operating context with the same rules as /playback.
    context = operating_context(context)

    policy = AllocationPolicy.parse(envelope.get("policy"))

    films_raw = None
    for field in FILMS_FIELDS:
        if field in envelope and envelope[field] is not None:
            films_raw = envelope[field]
            break
    if not isinstance(films_raw, list) or not films_raw:
        # Allow a /playback-style envelope (one top-level text clue) so the
        # checklist endpoint can also serve a single-film verification order.
        top_text = envelope.get("text", "")
        if isinstance(top_text, str) and top_text.strip():
            pinned = {field: envelope[field] for field in ARCHIVE_NO_FIELDS
                      if envelope.get(field) is not None}
            films_raw = [{"text": top_text,
                          "context": envelope.get("context", {}),
                          "limit": envelope.get("limit", DEFAULT_CLUE_LIMIT),
                          **pinned}]
        else:
            raise InputError("films: provide at least one film clue")
    rows(films_raw, "films", MAX_FILMS)

    clues: list[ClueRequest] = []
    seen_ids: set[str] = set()
    for index, row in enumerate(films_raw):
        clue = object_value(row, f"film {index + 1}")
        default_id = f"film-{index + 1}"
        clue_id = wording(clue.get("clue_id", clue.get("id", default_id)),
                         "clue_id", 80) or default_id
        if clue_id in seen_ids:
            raise InputError(f"duplicate clue_id: {clue_id}")
        seen_ids.add(clue_id)

        text_value = clue.get("text", "")
        if text_value is None:
            text_value = ""
        if not isinstance(text_value, str):
            raise InputError(f"film {clue_id}: text must be a string")
        text = wording(text_value, f"film {clue_id}.text", 600)

        archive_no = _first_string(clue, ARCHIVE_NO_FIELDS, f"film {clue_id}", 160)
        if not text and not archive_no:
            raise InputError(f"film {clue_id}: text or subtitle archive number required")

        priority = integer(clue.get("priority", 0), f"film {clue_id}.priority",
                           -1_000_000, 1_000_000)
        limit = integer(clue.get("limit", DEFAULT_CLUE_LIMIT), f"film {clue_id}.limit",
                        1, MAX_CLUE_LIMIT)
        clue_context = object_value(clue.get("context", {}), f"film {clue_id}.context")
        clues.append(ClueRequest(index, clue_id, text, archive_no, priority,
                                 limit, dict(clue_context)))

    return ChecklistRequest(order_no=order_no, at=at, capacity=capacity, context=context,
                            policy=policy, films=tuple(clues), source=envelope)
