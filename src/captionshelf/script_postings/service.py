from ..domain import InputError, LicencedAssets, integer
from .contracts import ordered
from .ranking_signals import search


def retrieve(query, source, allowed, frame):
    if source.subtitle_release != frame.subtitle_release:
        raise InputError('retrieval received a different release')
    visible = LicencedAssets(source.subtitle_release, tuple(allowed), source.rights_data, source.archive_rejections)
    section = frame.data.get('config', {}).get('retrieval', {})
    if not isinstance(section, dict):
        raise InputError('invalid retrieval settings')
    result = search(query, visible, section)
    wire_counts(result)
    budget = integer(section.get('budget', 40), 'recall budget', 1, 150)
    return tuple(ordered(result)[:budget])


def explain(offers):
    channels = {}
    for entry in offers:
        for trail in entry.match_routes:
            channels[trail] = channels.get(trail, 0) + 1
    return {'recall_count': len(offers), 'channel_counts': channels}


def _recall_report(query, source, allowed, frame):
    from .ranking_signals import inspect_recall

    if source.subtitle_release != frame.subtitle_release:
        raise InputError('cannot compare different index revisions')
    visible = LicencedAssets(source.subtitle_release, tuple(allowed), source.rights_data, source.archive_rejections)
    section = frame.data.get('config', {}).get('retrieval', {})
    details = inspect_recall(query, visible, section)
    details['generation'] = visible.subtitle_release.generation
    details['searchable_records'] = len(visible.records)
    return details


def index_identity(source, allowed):
    from ..domain import fingerprint

    revision = source.subtitle_release
    corpus = [(record.key, record.updated) for record in allowed]
    return fingerprint((revision.generation, revision.digest, sorted(corpus)))


def recall_coverage(query, offers):
    requested = set(query.script_terms)
    supported = set()
    candidate_routes = set()
    for result in offers:
        supported.update(result.alignment_basis.get('matched', ()))
        candidate_routes.update(result.match_routes)
    overlap = requested & supported
    return {'total_terms':len(requested),'covered_terms':len(overlap),
            'unmatched':sorted(requested-overlap), 'distinct_routes':len(candidate_routes),
            'coverage':len(overlap)/len(requested) if requested else 0.0}


def compare_recall(query, offers):
    return explain(offers) | {'term_coverage':recall_coverage(query, offers)}


def wire_counts(offers):
    unique = {offer.record.key for offer in offers}
    if len(unique) != len(offers):
        raise InputError('retrieval returned a duplicate identifier')
    return len(unique)


from .ranking_signals import inspection_depth
from dataclasses import replace


def diagnose(query, source, allowed, frame):
    visible = tuple(allowed)
    trace = _recall_report(query,source,visible,frame)
    return {**trace, "coverage_profile":inspection_depth(replace(source,records=visible),query)}
