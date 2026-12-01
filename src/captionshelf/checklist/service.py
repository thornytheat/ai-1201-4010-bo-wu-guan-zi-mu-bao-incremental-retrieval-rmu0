"""Build one pre-exhibition verification checklist from several film clues.

Each clue runs the same decision pipeline as ``POST /playback``
(intake -> edition resolve -> rights gate -> recall -> ranking -> operational
screening) with its own query object and features.  Clue computations never
share mutable statistics; the only cross-clue step is the pure capacity
allocation in :mod:`captionshelf.checklist.allocator`.

The aggregate order is persisted by :class:`captionshelf.ledger.RightsRegister`
under the client order number, so retrying the same单号 after a publication
returns the originally issued list instead of recomputing against the new
edition.
"""
from __future__ import annotations

from typing import Any

from ..domain import InputError, is_visible, live, read_records
from ..projection_query.service import preflight
from ..subtitle_deltas.service import resolve as resolve_source
from ..usage_rights.service import filter_records
from ..usage_rights.contracts import HoldIndex
from ..usage_rights.restrictions import allowed, extra_gate
from ..script_postings.service import retrieve
from ..sync_order.service import rank
from ..playback_inventory.outcome import issue, screen_record
from .allocator import Allocation, Candidate, ClueAssessment, allocate
from .contracts import parse_checklist


def resolve_archive_pin(frame_data: dict, archive_no: str):
    """Locate the record carrying the explicitly written subtitle archive number.

    Precedence: record ``id`` -> free-form ``meta.archive_no`` ->
    ``meta.asset_ref`` (the package manifest number).  Ties resolve to the
    deterministic smallest key, preferring a record live and visible at the
    query instant.
    """
    records, _rejected = read_records(frame_data.get("records", []))
    by_key = {record.key: record for record in records}
    if archive_no in by_key:
        return by_key[archive_no], "record-id"

    meta_matches = [
        record for record in records
        if str(record.subtitle_parameters.get("archive_no", "")) == archive_no
        or str(record.subtitle_parameters.get("subtitle_archive_no", "")) == archive_no
        or str(record.subtitle_parameters.get("asset_ref", "")) == archive_no
    ]
    if not meta_matches:
        return None, ""
    meta_matches.sort(key=lambda record: record.key)
    return meta_matches[0], "archive-metadata"


def _pin_denial_reasons(pinned, query, frame) -> tuple[str, ...]:
    reasons: set[str] = set()
    try:
        windows = HoldIndex.parse(frame.data.get("holds", []))
        reasons.update(windows.blocked(pinned, query))
        extra = extra_gate(query.playback_settings, pinned.subtitle_parameters)
        if extra:
            reasons.add(extra)
        judgment = allowed(pinned, query, frame.data.get("config", {}))
        if not judgment.allowed:
            reasons.update(judgment.diagnostics)
    except InputError:
        reasons.add("invalid-operational-metadata")
    return tuple(sorted(reasons))


def assess_clue(clue, actor, frame, at: int) -> ClueAssessment:
    """Compute one film clue's independent candidate assessment."""
    # ``clue.context`` already contains request-shared context with the clue's
    # own overrides applied (see evaluate_checklist).
    raw = {"text": clue.text, "context": dict(clue.context),
           "limit": clue.limit, "at": at}
    # Request-level shared context is passed by the caller through clue.context
    # merge in build_checklist; keep the clue's own overrides authoritative.
    query = preflight(raw, actor, frame, at)

    entry = resolve_source(frame, query)
    admitted, denials = filter_records(query, entry, frame)
    offers = retrieve(query, entry, admitted, frame)
    choice = rank(query, offers, entry, frame)

    assessment = ClueAssessment(clue=clue, denials=dict(denials))

    # ---- Explicit archive number: a hard pin, never a substitution ----------
    pinned_record = None
    pin_match = ""
    if clue.archive_no:
        pinned_record, pin_match = resolve_archive_pin(frame.data, clue.archive_no)
        assessment.pin_match = pin_match
        if pinned_record is None:
            assessment.pin_status = "missing"
        elif not live(pinned_record, at):
            assessment.pin_status = "not-live"
        elif not is_visible(pinned_record, actor):
            assessment.pin_status = "not-visible"
        else:
            assessment.pin_status = "resolved"

    admitted_keys = {record.key for record in admitted}
    candidates: list[Candidate] = []
    for position, hit in enumerate(choice.playback_packages, 1):
        package, reason = screen_record(query, hit.record)
        is_pinned = (assessment.pin_status == "resolved"
                     and pinned_record is not None
                     and hit.record.key == pinned_record.key)
        candidates.append(Candidate.from_hit(
            hit, position, package is not None, reason or "", package,
            pinned=is_pinned, pin_match=pin_match if is_pinned else ""))

    if (assessment.pin_status == "resolved" and pinned_record is not None
            and pinned_record.key in admitted_keys
            and pinned_record.key not in {candidate.key for candidate in candidates}):
        package, reason = screen_record(query, pinned_record)
        candidates.append(Candidate.forced(
            pinned_record, len(candidates) + 1, package is not None, reason or "",
            package, pin_match))

    if assessment.pin_status == "resolved" and pinned_record is not None \
            and pinned_record.key not in admitted_keys:
        assessment.pin_status = "denied"
        assessment.pin_reasons = _pin_denial_reasons(pinned_record, query, frame)

    assessment.candidates = tuple(candidates)

    # ---- Manual-review reasons (never silently substitute a pinned item) -----
    reasons: list[str] = []
    if clue.archive_no:
        if assessment.pin_status == "missing":
            reasons.append(f"pinned-archive-missing:{clue.archive_no}")
        elif assessment.pin_status == "not-live":
            reasons.append("pinned-archive-not-live")
        elif assessment.pin_status == "not-visible":
            reasons.append("pinned-archive-not-visible")
        elif assessment.pin_status == "denied":
            reasons.extend(f"pinned-archive-denied:{reason}" for reason in assessment.pin_reasons)
        elif assessment.pin_status == "resolved":
            pinned_candidate = next((c for c in candidates if c.pinned), None)
            if pinned_candidate is None or not pinned_candidate.operational:
                cause = pinned_candidate.screen_reason if pinned_candidate else "not-admitted"
                reasons.append(f"pinned-archive-unusable:{cause or 'unknown'}")

    if not reasons and not assessment.viable:
        instruction = issue(query, choice)
        reasons.append(instruction.checks[0] if instruction.checks
                        else "request-playback-copy-verification")
        for excluded in instruction.details.get("exclusions", ()):
            reasons.append(f"screen:{excluded}")
    assessment.manual_reasons = tuple(reasons)
    return assessment


def _entry_view(assignment, slot: int, group_sizes: dict[tuple[int, str], int]) -> dict[str, Any]:
    candidate = assignment.candidate
    group_size = group_sizes.get((assignment.clue_index, candidate.name_key), 1)
    return {
        "slot": slot,
        "clue_id": assignment.clue_id,
        "clue_index": assignment.clue_index,
        "role": assignment.role,
        "phase": assignment.phase,
        "pinned": candidate.pinned,
        "pin_match": candidate.pin_match or None,
        "id": candidate.key,
        "label": candidate.label,
        "name": candidate.label,
        "same_name": group_size > 1,
        "same_name_group": candidate.name_key,
        "same_name_group_size": group_size,
        "score": round(candidate.score, 6),
        "routes": list(candidate.routes),
        "evidence": candidate.evidence,
        "package": candidate.package,
        "operational": candidate.operational,
        "screen_reason": candidate.screen_reason or None,
    }


def serialize_checklist(request: ChecklistRequest, at: int, frame,
                        assessments: tuple[ClueAssessment, ...],
                        allocation: Allocation) -> dict[str, Any]:
    group_sizes: dict[tuple[int, str], int] = {}
    for assessment in assessments:
        counts: dict[str, int] = {}
        for candidate in assessment.viable:
            counts[candidate.name_key] = counts.get(candidate.name_key, 0) + 1
        for name_key, size in counts.items():
            group_sizes[(assessment.clue.index, name_key)] = size

    entries = [_entry_view(assignment, slot, group_sizes)
               for slot, assignment in enumerate(allocation.entries_in_order, 1)]
    assigned_keys = {(entry["clue_index"], entry["id"]) for entry in entries}

    films = []
    for assessment in assessments:
        report = next(item for item in allocation.per_clue
                      if item["index"] == assessment.clue.index)
        films.append({
            "clue_id": assessment.clue.clue_id,
            "index": assessment.clue.index,
            "text": assessment.clue.text,
            "archive_no": assessment.clue.archive_no or None,
            "priority": assessment.clue.priority,
            "candidate_limit": assessment.clue.limit,
            "qualified": report["qualified"],
            "status": report["status"],
            "primary_key": report["primary_key"],
            "allocated_keys": report["allocated_keys"],
            "same_name_groups": report["same_name_groups"],
            "pin": {
                "requested": assessment.clue.archive_no or None,
                "status": assessment.pin_status,
                "match": assessment.pin_match or None,
                "reasons": list(assessment.pin_reasons),
            },
            "candidates": [
                {
                    "rank": candidate.rank,
                    "id": candidate.key,
                    "label": candidate.label,
                    "name": candidate.label,
                    "same_name_group": candidate.name_key,
                    "score": round(candidate.score, 6),
                    "pinned": candidate.pinned,
                    "pin_match": candidate.pin_match or None,
                    "operational": candidate.operational,
                    "screen_reason": candidate.screen_reason or None,
                    "package_ref": (candidate.package or {}).get("package"),
                }
                for candidate in assessment.candidates
            ],
            "gate_reasons": assessment.denials,
            "manual_reasons": list(assessment.manual_reasons),
        })

    alternates: list[dict[str, Any]] = []
    for deferred in allocation.deferred:
        alternates.append({
            "clue_id": deferred.clue_id,
            "clue_index": deferred.clue_index,
            "id": deferred.key,
            "label": deferred.label,
            "name": deferred.label,
            "same_name": deferred.same_name,
            "same_name_group": deferred.name_key,
            "score": round(deferred.score, 6),
            "rank": deferred.rank,
            "reason": deferred.reason,
        })
    deferred_keys = {(item["clue_index"], item["id"]) for item in alternates}
    for assessment in assessments:
        for candidate in assessment.candidates:
            identity = (assessment.clue.index, candidate.key)
            if identity in assigned_keys or identity in deferred_keys:
                continue
            alternates.append({
                "clue_id": assessment.clue.clue_id,
                "clue_index": assessment.clue.index,
                "id": candidate.key,
                "label": candidate.label,
                "name": candidate.label,
                "same_name": candidate.name_key in
                             {c.name_key for c in assessment.viable if c.key != candidate.key},
                "same_name_group": candidate.name_key,
                "score": round(candidate.score, 6),
                "rank": candidate.rank,
                "reason": (f"operationally-screened:{candidate.screen_reason}"
                           if candidate.screen_reason else "not-operational"),
            })

    manual_reviews = [
        {"clue_id": assessment.clue.clue_id, "index": assessment.clue.index,
         "archive_no": assessment.clue.archive_no or None,
         "reasons": list(assessment.manual_reasons)}
        for assessment in assessments if assessment.manual_reasons
    ]

    warnings = [f"film-{item['clue_id']}-outside-capacity"
                for item in allocation.per_clue if item["status"] == "capacity-waiting"]
    same_name_groups_total = sum(
        1 for report in allocation.per_clue for _name, keys in report["same_name_groups"].items())
    pinned_entries = sum(1 for entry in entries if entry["pinned"])

    return {
        "order_no": request.order_no,
        "order_id": request.order_no,
        "checklist_id": request.order_no,
        "status": "manual-review" if manual_reviews else "release-checklist",
        "at": at,
        "capacity": request.capacity,
        "cursor": frame.subtitle_release.cursor,
        "generation": frame.subtitle_release.generation,
        "edition_digest": frame.subtitle_release.digest,
        "allocation": allocation.decision,
        "checklist": entries,
        # Vocabulary aliases for callers that read the list as items/entries.
        "entries": entries,
        "items": entries,
        "films": films,
        "alternates": alternates,
        "manual_reviews": manual_reviews,
        "warnings": warnings,
        "audit": {
            "films": len(assessments),
            "entries": len(entries),
            "same_name_groups": same_name_groups_total,
            "pinned_entries": pinned_entries,
            "replayed": False,
        },
    }


def evaluate_checklist(body: Any, actor, store, clock) -> dict[str, Any]:
    """Parse, evaluate and serialize a checklist without persisting it."""
    from dataclasses import replace

    request = parse_checklist(body)
    point = clock()
    at = request.at if request.at is not None else point
    if not actor.operator and at != point:
        raise InputError("only operators can replay a historical or future view")
    frame, _head = store.frame(at)

    # Merge request-level shared context under each clue's own overrides.
    assessments = []
    for clue in request.films:
        merged_clue = replace(clue, context={**request.context, **clue.context})
        assessments.append(assess_clue(merged_clue, actor, frame, at))

    allocation = allocate(tuple(assessments), request.capacity, request.policy)
    return serialize_checklist(request, at, frame, tuple(assessments), allocation)


# Conventional alias for callers that think of the workflow as "building" a list.
build_checklist = evaluate_checklist


def create_checklist_order(desk, body: Any, actor) -> dict[str, Any]:
    """Persisted get-or-create entry point mirroring ``PlaybackDesk.checklist``."""
    return desk.checklist(body, actor)
