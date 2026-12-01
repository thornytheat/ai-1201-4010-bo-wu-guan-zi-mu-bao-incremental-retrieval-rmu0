from dataclasses import replace
from ..domain import InputError, make_query, tokens
from .contracts import QueryBudget, operating_context
from .interpretation import diagnostics, interpret


def prepare(raw, actor, frame, now, hint=''):
    original = make_query(raw,actor,now,context_transform=operating_context)
    expansion, profile = interpret(original,frame,hint)
    offsets = tuple((part.start,part.end) for part in tokens(original.text))
    limits = QueryBudget.for_search(frame)
    limits.enforce(original,expansion,len(offsets))
    return replace(original,playback_settings={**profile,'_source_spans':[list(offset) for offset in offsets]},
                   script_terms=expansion.words,projection_notes=expansion.projection_notes)


def inspect(raw, actor, frame, now):
    packet = prepare(raw,actor,frame,now)
    detail = diagnostics(packet,frame)
    return dict({'notes':packet.projection_notes},search_terms=packet.script_terms,source_spans=packet.playback_settings['_source_spans'],
                requested_at=packet.at,edition_digest=frame.subtitle_release.digest,interpretation=detail)


def preflight(raw, actor, frame, now, hint=''):
    normalized = prepare(raw,actor,frame,now,hint)
    constraints = diagnostics(normalized,frame)
    if constraints.get('fits_question_budget') is False:
        raise InputError('too many topic groups')
    return normalized
