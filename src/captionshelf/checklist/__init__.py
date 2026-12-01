"""Pre-exhibition film verification checklist (核片清单).

Public entry points:

* :func:`parse_checklist` -- validate and normalize a checklist envelope.
* :func:`evaluate_checklist` -- compute the list without persistence.
* :func:`allocate` -- the pure capacity/trade-off allocator.
* :class:`captionshelf.engine.PlaybackDesk.checklist` -- persisted, idempotent
  order creation/replay used by the HTTP and CLI surfaces.
"""
from .contracts import (AllocationPolicy, ChecklistRequest, ClueRequest,
                        parse_checklist)
from .allocator import (Allocation, Assignment, Candidate, ClueAssessment,
                        allocate)
from .service import (assess_clue, evaluate_checklist, build_checklist,
                      create_checklist_order, serialize_checklist)

__all__ = [
    "AllocationPolicy", "ChecklistRequest", "ClueRequest", "parse_checklist",
    "Allocation", "Assignment", "Candidate", "ClueAssessment", "allocate",
    "assess_clue", "evaluate_checklist", "build_checklist",
    "create_checklist_order", "serialize_checklist",
]
