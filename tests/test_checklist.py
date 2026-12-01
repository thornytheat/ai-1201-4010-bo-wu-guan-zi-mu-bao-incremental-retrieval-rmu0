"""Acceptance tests for the multi-film pre-exhibition checklist (核片清单).

Covers the five guarantees in the curator's brief:

* one retrieval envelope with several film clues yields one capacity-bounded
  checklist;
* tight slots explicitly trade same-name disambiguation candidates against
  coverage of other films;
* changing one film's clue leaves every other film's qualification and
  candidate evidence untouched within the same edition;
* a clue carrying an explicit subtitle archive number is pinned to that
  record and is never replaced by another package;
* retrying the same order number after a collection re-version returns the
  original checklist and creates no new order.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler
import unittest

from captionshelf.api import CHECKLIST_ENDPOINTS, credentials, server
from captionshelf.checklist import AllocationPolicy, allocate, parse_checklist
from captionshelf.checklist.allocator import Candidate, ClueAssessment
from captionshelf.checklist.contracts import ClueRequest
from captionshelf.checklist.names import normalized_name
from captionshelf.domain import InputError, ScreenArchivist
from captionshelf.engine import PlaybackDesk
from tests.runtime_data import CaseData


def caption(rid, label, **overrides):
    meta = {
        "language": "en",
        "program": overrides.pop("program", label.lower()),
        "asset_ref": overrides.pop("asset_ref", f"PKG-{rid}"),
        "license_ref": f"LIC-{rid}",
        "container": "srt",
        "fps": 25,
        "drift_ms": 0,
        "devices": ["dcp"],
        "quality": 0.9,
        "checks": 10,
    }
    meta.update(overrides.pop("meta", {}))
    row = {
        "id": rid,
        "label": label,
        "text": overrides.pop("text", label),
        "tags": overrides.pop("tags", []),
        "roles": overrides.pop("roles", []),
        "begin": overrides.pop("begin", 0),
        "until": overrides.pop("until", 10 ** 9),
        "updated": overrides.pop("updated", 0),
        "meta": meta,
    }
    row.update(overrides)
    return row


def custom_desk(testcase, records, clock=5000):
    scratch = TemporaryDirectory()
    testcase.addCleanup(scratch.cleanup)
    desk = PlaybackDesk(Path(scratch.name) / "checklist.sqlite", lambda: clock)
    desk.seed({"effective": 1000, "initial": {"records": records}})
    actor = ScreenArchivist("curator", frozenset({"media-archive"}), True)
    return desk, actor


CUSTOM_RECORDS = [
    caption("a1", "The Long Night", quality=0.5, checks=0, updated=0),
    caption("a2", "The Long Night", quality=0.99, checks=100, updated=4000),
    caption("b1", "Morning Mist", quality=0.8, checks=5),
    caption("b2", "Morning Mist Take Two", quality=0.7, checks=2),
    caption("c1", "River Song", quality=0.8, checks=5),
    caption("law-1", "Restricted Title", roles=["lawyer"]),
]

SHARED_CONTEXT = {"language": "en", "format": "srt", "fps": 25, "max_drift_ms": 1000}


def checklist_body(order_no="ORD-1", capacity=3, policy=None, at=5000,
                   films=None, **film_overrides):
    if films is None:
        films = [
            {"clue_id": "A", "text": "The Long Night"},
            {"clue_id": "B", "text": "Morning Mist"},
            {"clue_id": "C", "text": "River Song"},
        ]
    for clue_id, patch in film_overrides.items():
        for film in films:
            if film["clue_id"] == clue_id:
                film.update(patch)
    body = {"order_no": order_no, "at": at, "capacity": capacity,
            "context": dict(SHARED_CONTEXT), "films": films}
    if policy is not None:
        body["policy"] = policy
    return body


class TestChecklistAllocation(unittest.TestCase):
    def setUp(self):
        self.desk, self.actor = custom_desk(self, CUSTOM_RECORDS)

    def test_one_list_covers_every_film_at_base_capacity(self):
        result = self.desk.checklist(checklist_body(capacity=3), self.actor)
        self.assertEqual(result["status"], "release-checklist")
        entries = result["checklist"]
        self.assertEqual(len(entries), 3)
        # Exactly one primary slot per film, in clue order.
        self.assertEqual([e["clue_id"] for e in entries], ["A", "B", "C"])
        self.assertTrue(all(e["role"] == "primary" for e in entries))
        # a2 is the stronger same-name candidate and wins A's primary.
        self.assertEqual(next(e for e in entries if e["clue_id"] == "A")["id"], "a2")
        decision = result["allocation"]
        self.assertEqual(decision["covered_films"], 3)
        self.assertTrue(decision["coverage_complete"])
        self.assertEqual(decision["same_name_alternate_slots"], 0)
        # The early-eliminated same-name twin stays visible with a reason.
        deferred = {item["id"]: item for item in result["alternates"]}
        self.assertIn("a1", deferred)
        self.assertEqual(deferred["a1"]["reason"], "capacity")
        self.assertTrue(deferred["a1"]["same_name"])

    def test_spare_slot_keeps_one_same_name_alternate(self):
        result = self.desk.checklist(checklist_body(order_no="ORD-2", capacity=4), self.actor)
        ids = [e["id"] for e in result["checklist"]]
        self.assertEqual(set(ids), {"a2", "a1", "b1", "c1"})
        roles = {(e["clue_id"], e["role"]) for e in result["checklist"]}
        self.assertIn(("A", "same-name-alternate"), roles)
        alternate = next(e for e in result["checklist"]
                         if e["role"] == "same-name-alternate")
        self.assertEqual(alternate["id"], "a1")
        self.assertEqual(result["allocation"]["same_name_alternate_slots"], 1)
        self.assertEqual(result["allocation"]["slots_used"], 4)

    def test_tight_capacity_cuts_films_by_fixed_order(self):
        result = self.desk.checklist(checklist_body(order_no="ORD-3", capacity=2), self.actor)
        self.assertEqual([(e["clue_id"], e["id"]) for e in result["checklist"]],
                         [("A", "a2"), ("B", "b1")])
        waiting = next(film for film in result["films"] if film["clue_id"] == "C")
        self.assertEqual(waiting["status"], "capacity-waiting")
        self.assertFalse(result["allocation"]["coverage_complete"])
        deferred = {item["id"]: item for item in result["alternates"]}
        self.assertEqual(deferred["c1"]["reason"], "clue-out-of-capacity")
        self.assertIn("film-C-outside-capacity", result["warnings"])

    def test_per_clue_same_name_cap_is_a_policy_decision(self):
        body = checklist_body(order_no="ORD-4", capacity=4,
                              policy={"same_name_extra_cap": 0})
        result = self.desk.checklist(body, self.actor)
        entry_ids = {e["id"] for e in result["checklist"]}
        # The capped same-name twin is excluded from the list...
        self.assertNotIn("a1", entry_ids)
        a1 = next(item for item in result["alternates"] if item["id"] == "a1")
        self.assertEqual(a1["reason"], "same-name-per-clue-cap")
        # ...while a differently named extra may still use a spare slot.
        self.assertEqual(entry_ids, {"a2", "b1", "c1", "b2"})
        b2_entry = next(e for e in result["checklist"] if e["id"] == "b2")
        self.assertEqual(b2_entry["role"], "extra")

    def test_score_first_policy_merges_extras_by_evidence(self):
        body = checklist_body(order_no="ORD-5", capacity=4,
                              policy={"same_name_first": False})
        result = self.desk.checklist(body, self.actor)
        extras = [e for e in result["checklist"] if e["role"] != "primary"]
        self.assertEqual(len(extras), 1)
        # The single spare slot goes to the highest-scored extra candidate.
        scored = []
        for film in result["films"]:
            primary = film["primary_key"]
            for candidate in film["candidates"]:
                if candidate["operational"] and candidate["id"] != primary:
                    scored.append((candidate["score"], candidate["id"]))
        expected_id = max(scored)[1]
        self.assertEqual(extras[0]["id"], expected_id)

    def test_changing_one_clue_leaves_other_films_qualification_unchanged(self):
        first = self.desk.checklist(checklist_body(order_no="ISO-1", capacity=4), self.actor)
        changed = checklist_body(order_no="ISO-2", capacity=4,
                                 **{"A": {"text": "The Long Night Director Cut"}})
        second = self.desk.checklist(changed, self.actor)
        for clue_id in ("B", "C"):
            before = next(f for f in first["films"] if f["clue_id"] == clue_id)
            after = next(f for f in second["films"] if f["clue_id"] == clue_id)
            self.assertEqual(before["candidates"], after["candidates"],
                             f"{clue_id} candidate evidence must be isolated")
            self.assertEqual(before["allocated_keys"], after["allocated_keys"])
            self.assertEqual(before["qualified"], after["qualified"])
        # The edited clue itself is recomputed.
        a_before = next(f for f in first["films"] if f["clue_id"] == "A")
        a_after = next(f for f in second["films"] if f["clue_id"] == "A")
        self.assertIn("Director Cut", a_after["text"])
        self.assertNotEqual(a_before["text"], a_after["text"])

    def test_coverage_order_priority_is_deterministic(self):
        body = checklist_body(order_no="PRI-1", capacity=2,
                              policy={"coverage_order": "priority"})
        body["films"][2]["priority"] = 10  # C jumps ahead of B in coverage
        result = self.desk.checklist(body, self.actor)
        self.assertEqual([e["clue_id"] for e in result["checklist"]], ["A", "C"])


class TestArchivePin(unittest.TestCase):
    def setUp(self):
        self.desk, self.actor = custom_desk(self, CUSTOM_RECORDS)

    def test_explicit_archive_number_pins_the_record(self):
        body = checklist_body(order_no="PIN-1", capacity=4,
                              **{"A": {"archive_no": "a1"}})
        result = self.desk.checklist(body, self.actor)
        a_entries = [e for e in result["checklist"] if e["clue_id"] == "A"]
        self.assertEqual(a_entries[0]["id"], "a1")
        self.assertTrue(a_entries[0]["pinned"])
        self.assertEqual(a_entries[0]["role"], "primary")
        # The higher-scored same-name twin never replaces the pinned item.
        self.assertFalse(any(e["clue_id"] == "A" and e["role"] == "primary"
                             and e["id"] == "a2" for e in result["checklist"]))
        film_a = next(f for f in result["films"] if f["clue_id"] == "A")
        self.assertEqual(film_a["pin"]["status"], "resolved")
        self.assertEqual(film_a["pin"]["match"], "record-id")

    def test_archive_number_accepts_package_manifest_ref(self):
        body = checklist_body(order_no="PIN-2", capacity=3,
                              **{"A": {"archive_no": "PKG-a1"}})
        result = self.desk.checklist(body, self.actor)
        main = next(e for e in result["checklist"] if e["clue_id"] == "A")
        self.assertEqual(main["id"], "a1")
        self.assertTrue(main["pinned"])

    def test_missing_archive_number_goes_manual_without_substitute(self):
        body = checklist_body(order_no="PIN-3", capacity=5)
        body["films"].append({"clue_id": "D", "text": "Ghost Title",
                              "archive_no": "does-not-exist"})
        result = self.desk.checklist(body, self.actor)
        self.assertEqual(result["status"], "manual-review")
        review = next(m for m in result["manual_reviews"] if m["clue_id"] == "D")
        self.assertTrue(any("pinned-archive-missing" in reason for reason in review["reasons"]))
        self.assertFalse(any(e["clue_id"] == "D" for e in result["checklist"]))
        film_d = next(f for f in result["films"] if f["clue_id"] == "D")
        self.assertEqual(film_d["pin"]["status"], "missing")
        self.assertFalse(film_d["qualified"])

    def test_unreadable_archive_pin_goes_manual_without_substitute(self):
        body = checklist_body(order_no="PIN-4", capacity=5,
                              **{"D": {"text": "Restricted Title", "archive_no": "law-1"}})
        # The default body only has A/B/C; add D explicitly.
        body["films"].append({"clue_id": "D", "text": "Restricted Title",
                              "archive_no": "law-1"})
        result = self.desk.checklist(body, self.actor)
        self.assertEqual(result["status"], "manual-review")
        review = next(m for m in result["manual_reviews"] if m["clue_id"] == "D")
        self.assertTrue(any("pinned-archive-not-visible" in reason for reason in review["reasons"]))
        self.assertFalse(any(e["clue_id"] == "D" for e in result["checklist"]))

    def test_unusable_pinned_package_is_not_replaced_by_same_name_twin(self):
        records = [
            caption("pin-target", "Pinned Sync Title",
                    meta={"fps": 23.976, "drift_ms": 500}),
            caption("pin-twin", "Pinned Sync Title",
                    meta={"fps": 25, "drift_ms": 0}),
        ]
        desk, actor = custom_desk(self, records)
        body = {"order_no": "PIN-BAD-1", "at": 5000, "capacity": 3,
                "context": dict(SHARED_CONTEXT),
                "films": [{"clue_id": "D", "text": "Pinned Sync Title",
                           "archive_no": "pin-target"}]}
        result = desk.checklist(body, actor)
        self.assertEqual(result["status"], "manual-review")
        review = result["manual_reviews"][0]
        self.assertTrue(any("pinned-archive-unusable" in reason
                            and "requires-timecode-resynchronisation" in reason
                            for reason in review["reasons"]))
        # No package may take the pinned clue's slot...
        self.assertEqual(result["checklist"], [])
        self.assertEqual(result["allocation"]["pin_locked_films"], 1)
        # ...the operational same-name twin is retained but flagged pin-locked.
        locked = {item["id"]: item for item in result["alternates"]}
        self.assertEqual(locked["pin-twin"]["reason"], "archive-pin-locked")
        target = next(f for f in result["films"] if f["clue_id"] == "D")
        target_candidate = next(c for c in target["candidates"] if c["id"] == "pin-target")
        self.assertFalse(target_candidate["operational"])
        self.assertEqual(target_candidate["screen_reason"],
                         "requires-timecode-resynchronisation")

    def test_missing_pin_alongside_matching_text_still_has_no_substitute(self):
        body = checklist_body(order_no="PIN-MISS-TEXT", capacity=3)
        body["films"] = [{"clue_id": "A", "text": "The Long Night",
                          "archive_no": "no-such-archive"}]
        result = self.desk.checklist(body, self.actor)
        self.assertEqual(result["status"], "manual-review")
        self.assertEqual(result["checklist"], [])
        self.assertEqual(result["allocation"]["pin_locked_films"], 1)
        reasons = {item["id"]: item["reason"] for item in result["alternates"]}
        self.assertEqual(reasons["a1"], "archive-pin-locked")
        self.assertEqual(reasons["a2"], "archive-pin-locked")


class TestOrderReplay(unittest.TestCase):
    def setUp(self):
        self.desk, self.actor = custom_desk(self, CUSTOM_RECORDS)

    def test_same_order_number_after_revision_returns_original(self):
        body = checklist_body(order_no="REPLAY-1", capacity=4)
        first = self.desk.checklist(body, self.actor)
        self.assertEqual(first["cursor"], 1)

        replacement = caption("b1", "Morning Mist", quality=0.95, checks=5)
        publication = {
            "expected_cursor": 1,
            "effective": 9000,
            "patch": {"changes": [
                {"action": "upsert", "id": "b1", "at": 8000, "record": replacement}]},
        }
        issued = self.desk.publish(publication)
        self.assertEqual(issued["cursor"], 2)

        retry = self.desk.checklist(dict(body), self.actor)
        self.assertEqual(retry, first)
        # No new checklist order was created for the retry.
        self.assertEqual(self.desk.store.checklist_order_count(self.actor.key), 1)
        fetched = self.desk.store.get_checklist_order(self.actor.key, "REPLAY-1")
        self.assertEqual(fetched, first)

        # A brand-new order against the re-versioned archive sees cursor 2.
        fresh = self.desk.checklist({**body, "order_no": "REPLAY-2", "at": 9000},
                                    self.actor)
        self.assertEqual(fresh["cursor"], 2)
        self.assertNotEqual(fresh["edition_digest"], first["edition_digest"])
        self.assertEqual(self.desk.store.checklist_order_count(self.actor.key), 2)


class TestChecklistContract(unittest.TestCase):
    def test_capacity_and_films_are_validated(self):
        with self.assertRaisesRegex(InputError, "capacity"):
            parse_checklist({"films": [{"text": "x"}], "capacity": 0})
        with self.assertRaisesRegex(InputError, "films"):
            parse_checklist({"films": []})
        with self.assertRaisesRegex(InputError, "text or subtitle archive"):
            parse_checklist({"films": [{"clue_id": "z"}]})
        with self.assertRaisesRegex(InputError, "duplicate clue_id"):
            parse_checklist({"films": [{"clue_id": "x", "text": "a"},
                                      {"clue_id": "x", "text": "b"}]})

    def test_field_aliases_bind_to_contract(self):
        request = parse_checklist({
            "order_id": "ORDER-ALIAS", "limit": 2,
            "clues": [{"id": "c1", "archive_id": "cap-27", "text": "Tidal"}]})
        self.assertEqual(request.order_no, "ORDER-ALIAS")
        self.assertEqual(request.capacity, 2)
        self.assertEqual(request.films[0].clue_id, "c1")
        self.assertEqual(request.films[0].archive_no, "cap-27")

    def test_playback_style_single_text_envelope_becomes_one_clue(self):
        request = parse_checklist({"text": "Tidal ships exhibition",
                                   "archive_no": "cap-27", "limit": 5,
                                   "context": {"language": "zh-hans"}})
        self.assertEqual(len(request.films), 1)
        clue = request.films[0]
        self.assertEqual(clue.text, "Tidal ships exhibition")
        self.assertEqual(clue.archive_no, "cap-27")
        self.assertEqual(clue.limit, 5)
        # Top-level limit doubles as the checklist capacity alias.
        self.assertEqual(request.capacity, 5)

    def test_queries_list_alias_is_accepted(self):
        request = parse_checklist({"order_no": "Q-1", "queries": [
            {"text": "One", "context": {"language": "en"}},
            {"text": "Two"}]})
        self.assertEqual([f.clue_id for f in request.films], ["film-1", "film-2"])
        self.assertEqual(request.films[0].context, {"language": "en"})

    def test_allocator_respects_capacity_and_roles_directly(self):
        policy = AllocationPolicy(same_name_extra_cap=1, same_name_first=False)

        def cand(key, name, score, rank):
            return Candidate(key=key, label=name, name_key=normalized_name(name),
                            score=score, routes=(), evidence={}, group="g", rank=rank)

        clue = ClueRequest(index=0, clue_id="A", text="x", archive_no="",
                           priority=0, limit=8, context={})
        assessment = ClueAssessment(clue=clue, candidates=(
            cand("a-top", "Same Title", 0.9, 1),
            cand("a-twin", "Same Title", 0.8, 2),
            cand("a-other", "Different Name", 0.7, 3),
        ))
        allocation = allocate((assessment,), capacity=2, policy=policy)
        self.assertEqual([a.candidate.key for a in allocation.assignments],
                         ["a-top", "a-twin"])
        self.assertEqual(allocation.assignments[0].role, "primary")
        self.assertEqual(allocation.assignments[1].role, "same-name-alternate")


class TestChecklistWithSampleFixture(CaseData):
    def checklist_body(self, order_no="SAMPLE-CL", at=13000, capacity=4):
        return {
            "order_no": order_no, "at": at, "capacity": capacity,
            "context": dict(self.demo["request"]["context"]),
            "films": [
                {"clue_id": "main", "text": "Tidal ships exhibition",
                 "archive_no": "cap-27"},
                {"clue_id": "loop", "text": "Tidal ship loop",
                 "context": {"fps": 23.976, "max_drift_ms": 200}},
                {"clue_id": "board", "text": "Tidal ships audio board",
                 "context": {"language": "en"}},
            ],
        }

    def test_planted_same_name_pair_is_pinned_and_disambiguated(self):
        result = self.desk.checklist(self.checklist_body(), self.actor)
        self.assertEqual(result["status"], "release-checklist")
        first_entry = result["checklist"][0]
        self.assertEqual(first_entry["id"], "cap-27")
        self.assertTrue(first_entry["pinned"])
        ids = [e["id"] for e in result["checklist"]]
        # The newer same-label edition is retained as the disambiguation slot.
        self.assertIn("scheduled-replacement", ids)
        pinned_film = next(f for f in result["films"] if f["clue_id"] == "main")
        self.assertEqual(pinned_film["pin"]["status"], "resolved")
        self.assertTrue(any(c["id"] == "scheduled-replacement" and c["operational"]
                            for c in pinned_film["candidates"]))

    def test_retry_after_demo_incident_returns_frozen_original(self):
        body = self.checklist_body(order_no="SAMPLE-REPLAY", capacity=2)
        first = self.desk.checklist(body, self.actor)
        self.assertEqual(first["cursor"], 1)
        self.desk.publish(self.demo["incident"])
        retry = self.desk.checklist(dict(body), self.actor)
        self.assertEqual(retry, first)
        self.assertEqual(self.desk.store.checklist_order_count(self.actor.key), 1)
        fresh = self.desk.checklist(self.checklist_body(order_no="SAMPLE-FRESH"),
                                    self.actor)
        self.assertEqual(fresh["cursor"], 2)
        self.assertEqual(fresh["status"], "manual-review")


class TestChecklistHttp(CaseData):
    def start(self):
        instance = server(self.desk, credentials({}, self.demo), "127.0.0.1", 0)
        worker = Thread(target=instance.serve_forever, kwargs={"poll_interval": .02},
                         daemon=True)
        worker.start()
        self.addCleanup(instance.server_close)
        self.addCleanup(worker.join, 3)
        self.addCleanup(instance.shutdown)
        return instance

    def call(self, service, method, suffix, body=None, key="field-demo-local"):
        content = None if body is None else json.dumps(body).encode()
        request = Request(f"http://127.0.0.1:{service.server_port}{suffix}",
                          data=content, method=method,
                          headers={"Content-Type": "application/json",
                                   "Authorization": f"Bearer {key}"})
        opener = build_opener(ProxyHandler({}))
        try:
            response = opener.open(request, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_http_checklist_route_and_idempotent_replay(self):
        service = self.start()
        status, routes = self.call(service, "GET", "/routes")
        self.assertEqual(status, 200)
        for route in CHECKLIST_ENDPOINTS:
            self.assertIn(route, routes["POST"])
        body = {
            "order_no": "HTTP-CL-1", "at": 13000, "capacity": 2,
            "context": dict(self.demo["request"]["context"]),
            "films": [{"clue_id": "main", "text": "Tidal ships exhibition",
                       "archive_no": "cap-27"}],
        }
        status, first = self.call(service, "POST", "/checklists", body)
        self.assertEqual(status, 200)
        self.assertEqual(first["checklist"][0]["id"], "cap-27")

        # Alias route reaches the same workflow.
        status_alias, alias = self.call(service, "POST", "/checklist",
                                         {**body, "order_no": "HTTP-CL-ALIAS"})
        self.assertEqual(status_alias, 200)
        self.assertEqual(alias["order_no"], "HTTP-CL-ALIAS")

        # Advance the collection edition through the operator publication API.
        status_pub, _published = self.call(service, "POST", "/publications",
                                           self.demo["incident"])
        self.assertEqual(status_pub, 201)

        status_retry, retry = self.call(service, "POST", "/checklists", body)
        self.assertEqual(status_retry, 200)
        self.assertEqual(retry, first)

        status_get, stored = self.call(service, "GET",
                                       "/checklists?order_no=HTTP-CL-1")
        self.assertEqual(status_get, 200)
        self.assertEqual(stored, first)

        status_404, missing = self.call(service, "GET",
                                         "/checklists?order_no=never")
        self.assertEqual(status_404, 404)
        self.assertIn("error", missing)

        status_unauth, _ = self.call(service, "POST", "/checklists", body, key="bad-key")
        self.assertEqual(status_unauth, 401)


if __name__ == "__main__":
    unittest.main()
