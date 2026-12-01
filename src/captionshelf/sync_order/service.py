from ..domain import InputError
from .contracts import RankTuning, Selection
from .ordering import choose, decision_metrics


def _base_rank(query, offers, source, frame):
    if source.subtitle_release != frame.subtitle_release:
        raise InputError('ordering received a different release')
    section = frame.data.get('config', {}).get('ranking', {})
    if not isinstance(section, dict):
        raise InputError('invalid rank settings')
    tune = RankTuning.parse(section)
    if not offers:
        return Selection.absent('no-eligible-retrieval')
    filtered = tuple(item for item in offers if item.score >= tune.minimum)
    if not filtered:
        return Selection.absent('below-retrieval-floor', evaluated=len(offers))
    choice = choose(query, filtered, source, tune, section)
    alignment_basis = choice.package_summary | {'metrics':decision_metrics(query,choice,tune)}
    return Selection(choice.playback_packages,alignment_basis,choice.cause)


def compact_proof(entry):
    return {'id':entry.record.key,'label':entry.record.label,
            'score':round(entry.score, 6),'routes':entry.match_routes,'evidence':entry.alignment_basis}


def reference_report(selected, limit):
    rows = []
    for position, item in enumerate(selected.playback_packages[:limit],1):
        alignment_basis = compact_proof(item)
        alignment_basis['position'] = position
        alignment_basis['group'] = item.record.group
        rows.append(alignment_basis)
    return {'results':rows,'selected':len(selected.playback_packages),'cause':selected.cause,'evidence':selected.package_summary}


def compare_orders(reference, actual):
    base = {item.record.key:position for position,item in enumerate(reference,1)}
    differences = []
    for position, trial in enumerate(actual,1):
        previous = base.get(trial.record.key)
        if previous != position:
            differences.append({'key':trial.record.key,'from':previous,'to':position})
    new_ids = {trial.record.key for trial in actual}
    removed = [key for key in base if key not in new_ids]
    return {'moved':differences, 'removed':removed}


def score_intervals(selected):
    observations = [item.score for item in selected.playback_packages]
    if not observations:
        return {'low':None,'high':None,'gap':None,'ties':0}
    high = max(observations)
    low = min(observations)
    rounded = [round(value,9) for value in observations]
    return {'low':round(low,6),'high':round(high,6),'gap':round(high-low,6),
            'ties':len(rounded)-len(set(rounded))}


def explain_order(offered, selected, limit):
    info = reference_report(selected, limit)
    info['revision_to_order'] = compare_orders(offered, selected.playback_packages)
    info['score_band'] = score_intervals(selected)
    info['funnel'] = evidence_funnel(offered,selected)
    info['recall_to_selection'] = len(selected.playback_packages)/len(offered) if offered else 0.0
    return info


def select_position(selected, key):
    for position, item in enumerate(selected.playback_packages,1):
        if item.record.key == key:
            return position
    return None


def evidence_funnel(offered, selected):
    novel = {entry.record.key for entry in offered}
    accepted = {entry.record.key for entry in selected.playback_packages}
    if not accepted <= novel:
        raise InputError('ranking must preserve candidate provenance')
    return {'candidates':len(novel), 'selected':len(accepted), 'dropped':len(novel-accepted)}


from .ordering import final_policy


def rank(query, offers, source, frame):
    raw_choice = _base_rank(query,offers,source,frame)
    return final_policy(query,raw_choice)
