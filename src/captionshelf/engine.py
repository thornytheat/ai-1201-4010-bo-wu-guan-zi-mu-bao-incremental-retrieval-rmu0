from pathlib import Path
import json
import time

from .domain import ScreenArchivist, InputError, RevisionConflict, fingerprint, integer, object_value, rows, wording
from .ledger import RightsRegister
from .projection_query import service as intake
from .subtitle_deltas import service as sources
from .script_postings import service as recall
from .usage_rights import service as gate
from .sync_order import service as order
from .playback_inventory import service as dispatch
from .checklist.contracts import parse_checklist
from .checklist.service import evaluate_checklist
from .domain import CaptionRevision


class PlaybackDesk:
    def __init__(self, storage, clock=None):
        self.store = RightsRegister(storage)
        self.clock = clock or (lambda: int(time.time()))

    def publish(self, envelope):
        submitted = object_value(envelope, 'publication')
        at = integer(submitted.get('effective', self.clock()), 'effective')
        expected = integer(submitted.get('expected_cursor'), 'expected_cursor')
        changes = object_value(submitted.get('patch'), 'patch')
        frame = self.store.publish(expected,at, lambda state: sources.assemble(state,changes,at))
        return {'cursor':frame.subtitle_release.cursor,'generation':frame.subtitle_release.generation, 'digest':frame.subtitle_release.digest,
                'quarantined':sources.quarantine_summary(frame)}

    def seed(self, fixture):
        if not self.store.status()['cursor']:
            initial = {'expected_cursor':0,'effective':fixture['effective'],'patch':fixture['initial']}
            try:
                self.publish(initial)
            except RevisionConflict:
                if not self.store.status()['cursor']:
                    raise
        return self.store.status()

    def rollback(self, envelope):
        request = object_value(envelope, 'rollback')
        frame = self.store.rollback(request.get('expected_cursor'),request.get('effective',self.clock()),
                                    request.get('generation'))
        return {'cursor':frame.subtitle_release.cursor,'digest':frame.subtitle_release.digest,'generation':frame.subtitle_release.generation}

    def _read(self, raw, actor):
        envelope = object_value(raw, 'request')
        now = self.clock()
        at = integer(envelope.get('at', now), 'as-of time')
        if not actor.operator and at != now:
            raise InputError('only operators can replay a historical or future view')
        frame, head = self.store.frame(at)
        visibility = fingerprint((actor.key, sorted(actor.roles), actor.operator))
        session = wording(envelope.get('session', ''),'session',80)
        turn = integer(envelope.get('turn',0),'turn')
        anchor = ''
        if frame.subtitle_release.cursor == head and session and turn:
            anchor = self.store.contextual_hint(actor.key,session,turn,head,visibility)
        query = intake.preflight(envelope,actor,frame,now,anchor)
        entry = sources.resolve(frame,query)
        admitted, denials = gate.filter_records(query,entry,frame)
        offers = recall.retrieve(query,entry,admitted,frame)
        return query, frame, entry, admitted, denials, offers, visibility

    def decide(self, raw, actor):
        query, frame, entry, admitted, denials, offers, visibility = self._read(raw, actor)
        choice = order.rank(query,offers,entry,frame)
        overview = recall.compare_recall(query,offers)
        overview['index_digest'] = recall.index_identity(entry,admitted)
        payload, next_anchor = dispatch.finalize(query,choice,entry,frame,overview,denials)
        request_id = dispatch.receipt_identity(raw,query,entry.subtitle_release)
        receipt = dispatch.seal_receipt(payload,request_id)
        next_turn = (query.session,query.turn,visibility,next_anchor) if query.session else None
        return self.store.record(actor.key,request_id,entry.subtitle_release,receipt,next_turn)

    def batch(self, body, actor):
        submitted = rows(body, 'queries', 30)
        if any(not isinstance(row, dict) or row.get('session') for row in submitted):
            raise InputError('batch requires independent query objects')
        # Pin the server clock once for the batch. Every row still computes its own
        # candidate features, permission set and term contributions.
        point = self.clock()
        fixed = PlaybackDesk.__new__(PlaybackDesk)
        fixed.store = self.store
        fixed.clock = lambda: point
        replies = [fixed.decide(request, actor) for request in submitted]
        return {'results':replies,'reconciliation':dispatch.replay_summary(replies)}

    def checklist(self, body, actor):
        """Issue (or replay) the single pre-exhibition核片清单 for several clues.

        The order number is the idempotency key: a retry with the same单号
        returns the frozen original document even after the archive advances
        to a new publication cursor.
        """
        parsed = parse_checklist(body)
        existing = self.store.get_checklist_order(actor.key, parsed.order_no)
        if existing is not None:
            return existing
        response = evaluate_checklist(body, actor, self.store, self.clock)
        revision = CaptionRevision(response['cursor'], response['generation'],
                                   response['edition_digest'])
        stored, _created = self.store.save_checklist_order(
            actor.key, parsed.order_no, revision, response, self.clock())
        return stored

    # Vocabulary aliases for the same persisted checklist workflow.
    create_checklist = checklist
    build_checklist_order = checklist
    issue_checklist = checklist

    def diagnostics(self, raw, actor):
        if not actor.operator:
            raise InputError('diagnostics require operator role')
        query, frame, state, allowed, denials, offers, _ = self._read(raw,actor)
        assigned = order.rank(query,offers,state,frame)
        gate_info = gate.inspect_gate(query,state,frame)
        gate_info['active_withdrawals'] = gate.hold_overview(frame,query.at)
        gate_info['totals'] = gate.exclusion_counts(state,allowed,denials)
        return {'intake':intake.inspect(raw,actor,frame,query.at),'source':sources.inventory(frame,query),
                'gate':gate_info,'recall':recall.diagnose(query,state,allowed,frame),
                'ranking':order.explain_order(offers,assigned,query.limit),
                'released_cursor':frame.subtitle_release.cursor}


def fixture_at(source):
    data = json.loads(Path(source).read_text(encoding='utf-8'))
    return object_value(data, 'demonstration data')


def sample_actor(data):
    return ScreenArchivist(data['actor'],frozenset(data['roles']),True)
