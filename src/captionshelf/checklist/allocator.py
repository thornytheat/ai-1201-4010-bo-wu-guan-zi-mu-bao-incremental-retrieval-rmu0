"""Capacity-constrained allocation of checklist slots.

The allocation is deliberately a pure function of the independently computed
per-film assessments.  It implements the curator's trade-off in three explicit
phases:

1. **Coverage** -- every qualifying film gets its primary candidate before any
   film receives a second slot.  Coverage order is request order (or explicit
   priority), never candidate score, so changing one film's clue cannot move
   another film's primary qualification.
2. **Same-name disambiguation** -- spare slots go to extra candidates that
   share the primary candidate's name (the "same-name candidates" that are
   dangerous to discard early), globally ordered by evidence score and bounded
   per film by the policy cap.
3. **Other extras** -- remaining spare slots fill with differently named
   candidates.

Everything not placed is returned as a deferred record with a machine reason,
so no candidate disappears silently.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .contracts import AllocationPolicy, ClueRequest
from .names import normalized_name


ROLE_PRIMARY = "primary"
ROLE_SAME_NAME = "same-name-alternate"
ROLE_EXTRA = "extra"

REASON_CAPACITY = "capacity"
REASON_CLUE_CAPACITY = "clue-out-of-capacity"
REASON_SAME_NAME_CAP = "same-name-per-clue-cap"
REASON_PIN_LOCKED = "archive-pin-locked"


@dataclass(frozen=True)
class Candidate:
    key: str
    label: str
    name_key: str
    score: float
    routes: tuple[str, ...]
    evidence: dict
    group: str
    rank: int
    pinned: bool = False
    pin_match: str = ""
    operational: bool = True
    screen_reason: str = ""
    package: dict | None = None

    @classmethod
    def from_hit(cls, hit, rank: int, operational: bool, screen_reason: str,
                 package: dict | None, pinned: bool = False, pin_match: str = "") -> "Candidate":
        return cls(key=hit.record.key, label=hit.record.label,
                   name_key=normalized_name(hit.record.label), score=float(hit.score),
                   routes=tuple(hit.match_routes), evidence=dict(hit.alignment_basis),
                   group=hit.record.group, rank=rank, pinned=pinned, pin_match=pin_match,
                   operational=operational, screen_reason=screen_reason, package=package)

    @classmethod
    def forced(cls, record, rank: int, operational: bool, screen_reason: str,
               package: dict | None, pin_match: str) -> "Candidate":
        return cls(key=record.key, label=record.label, name_key=normalized_name(record.label),
                   score=0.0, routes=("archive-pin",),
                   evidence={"pinned": True, "pin_match": pin_match}, group=record.group,
                   rank=rank, pinned=True, pin_match=pin_match, operational=operational,
                   screen_reason=screen_reason, package=package)


@dataclass
class ClueAssessment:
    clue: ClueRequest
    candidates: tuple[Candidate, ...] = ()
    denials: dict = field(default_factory=dict)
    manual_reasons: tuple[str, ...] = ()
    pin_status: str = "none"          # none | resolved | missing | not-live | not-visible | denied
    pin_match: str = ""
    pin_reasons: tuple[str, ...] = ()

    @property
    def viable(self) -> tuple[Candidate, ...]:
        return tuple(candidate for candidate in self.candidates if candidate.operational)

    @property
    def pinned_candidate(self) -> Candidate | None:
        pinned = [candidate for candidate in self.candidates if candidate.pinned]
        if not pinned:
            return None
        return sorted(pinned, key=lambda c: (-c.score, c.rank, c.key))[0]

    @property
    def primary(self) -> Candidate | None:
        """The only candidate the allocator may place for this clue.

        A clue that carries an explicit archive number is pin-exclusive: the
        pinned record is the sole allowed primary.  If it is missing from the
        operational pool (unresolved, blocked or failing the playback screen)
        this returns ``None`` so no other package can be substituted.  Clues
        without a pin take the top-ranked operational candidate.
        """
        viable = self.viable
        if not viable:
            return None
        if self.clue.archive_no:
            pinned = [candidate for candidate in viable if candidate.pinned]
            if not pinned:
                return None
            return sorted(pinned, key=lambda c: (-c.score, c.rank, c.key))[0]
        return sorted(viable, key=lambda c: (c.rank, c.key))[0]

    @property
    def reference_name_key(self) -> str:
        """Name used to decide same-name flags for deferred candidates."""
        pinned = self.pinned_candidate
        if pinned is not None:
            return pinned.name_key
        primary = self.primary
        return primary.name_key if primary is not None else ""

    def candidate(self, key: str) -> Candidate | None:
        return next((c for c in self.candidates if c.key == key), None)


@dataclass(frozen=True)
class Assignment:
    clue_index: int
    clue_id: str
    candidate: Candidate
    role: str
    phase: str


@dataclass(frozen=True)
class Deferred:
    clue_index: int
    clue_id: str
    key: str
    label: str
    name_key: str
    score: float
    rank: int
    same_name: bool
    reason: str


@dataclass(frozen=True)
class Allocation:
    assignments: tuple[Assignment, ...]
    deferred: tuple[Deferred, ...]
    per_clue: tuple[dict, ...]
    decision: dict

    @property
    def entries_in_order(self) -> tuple[Assignment, ...]:
        role_order = {ROLE_PRIMARY: 0, ROLE_SAME_NAME: 1, ROLE_EXTRA: 2}
        return tuple(sorted(self.assignments,
                             key=lambda a: (a.clue_index, role_order[a.role],
                                             a.candidate.rank, a.candidate.key)))


def _defer(assessment: ClueAssessment, candidate: Candidate, reason: str,
           primary_name: str) -> Deferred:
    return Deferred(assessment.clue.index, assessment.clue.clue_id, candidate.key,
                    candidate.label, candidate.name_key, candidate.score, candidate.rank,
                    candidate.name_key == primary_name and bool(primary_name), reason)


def allocate(assessments: tuple[ClueAssessment, ...] | list[ClueAssessment],
             capacity: int, policy: AllocationPolicy) -> Allocation:
    assessments = tuple(assessments)
    assignments: list[Assignment] = []
    deferred: list[Deferred] = []
    selected_keys: dict[int, set[str]] = {}
    used = 0

    def place(assessment: ClueAssessment, candidate: Candidate, role: str, phase: str) -> None:
        nonlocal used
        assignments.append(Assignment(assessment.clue.index, assessment.clue.clue_id,
                                      candidate, role, phase))
        selected_keys.setdefault(assessment.clue.index, set()).add(candidate.key)
        used += 1

    # ---- Phase 1: one primary slot per qualifying film, fixed order ----------
    coverage_order = list(assessments)
    if policy.coverage_order == "priority":
        coverage_order.sort(key=lambda a: (-a.clue.priority, a.clue.index))

    covered: set[int] = set()
    primaries: dict[int, Candidate] = {}
    for assessment in coverage_order:
        if used >= capacity:
            break
        primary = assessment.primary
        if primary is None:
            continue
        place(assessment, primary, ROLE_PRIMARY, "coverage")
        covered.add(assessment.clue.index)
        primaries[assessment.clue.index] = primary

    # ---- Build spare-slot queues from the remaining viable candidates -------
    same_queue: list[tuple[float, int, str, ClueAssessment, Candidate]] = []
    other_queue: list[tuple[float, int, str, ClueAssessment, Candidate]] = []
    for assessment in assessments:
        index = assessment.clue.index
        if index not in covered:
            # No primary slot was assigned.  Distinguish an explicit archive
            # pin that cannot be honoured (other packages must never replace
            # it) from a plain capacity cut.
            reason = (REASON_PIN_LOCKED if assessment.clue.archive_no
                      and assessment.primary is None else REASON_CLUE_CAPACITY)
            for candidate in assessment.viable:
                deferred.append(_defer(assessment, candidate, reason,
                                       assessment.reference_name_key))
            continue
        primary = primaries[index]
        same_taken = 0
        for candidate in assessment.viable:
            if candidate.key == primary.key:
                continue
            if candidate.name_key == primary.name_key:
                if same_taken >= policy.same_name_extra_cap:
                    deferred.append(_defer(assessment, candidate, REASON_SAME_NAME_CAP,
                                           primary.name_key))
                    continue
                same_queue.append((candidate.score, index, candidate.key, assessment, candidate))
                same_taken += 1
            else:
                other_queue.append((candidate.score, index, candidate.key, assessment, candidate))

    def drain(queue, role: str) -> None:
        nonlocal used
        queue.sort(key=lambda item: (-item[0], item[1], item[2]))
        for score, index, key, assessment, candidate in queue:
            if used >= capacity:
                deferred.append(_defer(assessment, candidate, REASON_CAPACITY,
                                       primaries[index].name_key))
                continue
            place(assessment, candidate, role, "disambiguation" if role == ROLE_SAME_NAME
                  else "diversity")

    # ---- Phase 2/3: explicit trade-off ordering for spare slots -------------
    if policy.same_name_first:
        drain(same_queue, ROLE_SAME_NAME)
        drain(other_queue, ROLE_EXTRA)
    else:
        merged = [(*item, ROLE_SAME_NAME if item[4].name_key ==
                   primaries[item[1]].name_key else ROLE_EXTRA)
                  for item in same_queue + other_queue]
        merged.sort(key=lambda item: (-item[0], item[1], item[2]))
        for score, index, key, assessment, candidate, role in merged:
            if used >= capacity:
                deferred.append(_defer(assessment, candidate, REASON_CAPACITY,
                                       primaries[index].name_key))
                continue
            place(assessment, candidate, role, "score-marginal")

    # Any viable candidate not placed and not already deferred is a capacity miss.
    already = {(d.clue_index, d.key) for d in deferred}
    for assessment in assessments:
        index = assessment.clue.index
        chosen = selected_keys.get(index, set())
        primary_name = primaries[index].name_key if index in primaries else ""
        for candidate in assessment.viable:
            if candidate.key in chosen or (index, candidate.key) in already:
                continue
            deferred.append(_defer(assessment, candidate, REASON_CAPACITY, primary_name))

    # ---- Per-film report + decision summary ----------------------------------
    per_clue = []
    eligible = 0
    pin_locked = 0
    for assessment in assessments:
        primary = assessment.primary
        if primary is not None:
            eligible += 1
        elif assessment.clue.archive_no:
            pin_locked += 1
        keys = [a.candidate.key for a in assignments if a.clue_index == assessment.clue.index]
        if assessment.clue.index in covered:
            status = "allocated"
        elif primary is not None:
            status = "capacity-waiting"
        elif assessment.manual_reasons:
            status = "manual-review"
        else:
            status = "unqualified"
        name_groups: dict[str, list[str]] = {}
        for candidate in assessment.candidates:
            name_groups.setdefault(candidate.name_key, []).append(candidate.key)
        per_clue.append({
            "clue_id": assessment.clue.clue_id,
            "index": assessment.clue.index,
            "qualified": primary is not None,
            "status": status,
            "primary_key": primary.key if primary else None,
            "allocated_keys": keys,
            "same_name_groups": {name: sorted(keys_) for name, keys_ in sorted(name_groups.items())
                                if len(keys_) > 1},
        })

    same_slots = sum(1 for a in assignments if a.role == ROLE_SAME_NAME)
    extra_slots = sum(1 for a in assignments if a.role == ROLE_EXTRA)
    primary_slots = sum(1 for a in assignments if a.role == ROLE_PRIMARY)
    decision = {
        "rule": "coverage-first-then-same-name" if policy.same_name_first
        else "coverage-first-then-score",
        "policy": policy.echo(),
        "capacity": capacity,
        "slots_used": len(assignments),
        "films_submitted": len(assessments),
        "eligible_films": eligible,
        "covered_films": len(covered),
        "coverage_complete": len(covered) == eligible,
        "pin_locked_films": pin_locked,
        "primary_slots": primary_slots,
        "same_name_alternate_slots": same_slots,
        "extra_slots": extra_slots,
        "deferred_candidates": len(deferred),
        "rationale": [
            "one primary slot reserved per qualifying film before extra slots",
            "archive-number clues are pin-exclusive: only the named record may be placed",
            f"same-name alternates preferred for spare slots: {policy.same_name_first}",
            f"per-film same-name extra cap: {policy.same_name_extra_cap}",
            "uncovered films and unslotted candidates retain explicit deferral reasons",
        ],
    }
    return Allocation(tuple(assignments), tuple(deferred), tuple(per_clue), decision)
