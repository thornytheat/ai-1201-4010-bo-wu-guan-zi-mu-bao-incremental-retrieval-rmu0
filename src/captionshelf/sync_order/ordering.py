from dataclasses import replace
from ..domain import InputError, integer, number
from .contracts import Selection


def corroboration(record, query):
    quality = number(record.subtitle_parameters.get('quality', .5), 'inspection quality', 0, 1)
    count = integer(record.subtitle_parameters.get('checks', 0), 'independent checks', 0, 2000)
    failures = integer(record.subtitle_parameters.get('failures', 0), 'failed checks', 0, count)
    reliability = (quality*4 + count-failures)/(count+4)
    agrees = record.subtitle_parameters.get('zone') == query.playback_settings.get('zone') and bool(query.playback_settings.get('zone'))
    return reliability, bool(agrees), count


def choose(query, offers, source, tune, config):
    reliability_min = number(config.get('reliability_floor', .18), 'reliability floor', 0, 1)
    ranked = []
    rejected = 0
    for hit in offers:
        try:
            probability, local, checks = corroboration(hit.record, query)
        except InputError:
            rejected += 1
            continue
        if probability < reliability_min:
            rejected += 1
            continue
        recall, recent = tune.values(hit, query)
        utility = .59*(recall/(recall+.5)) + .28*probability + .1*recent + .03*local
        alignment_basis = hit.alignment_basis | {'inspection_support':round(probability, 5), 'checks':checks, 'freshness':round(recent, 5)}
        ranked.append(replace(hit, score=utility, alignment_basis=alignment_basis))
    if not ranked:
        return Selection.absent('no-inspection-support', rejected=rejected)
    ranked.sort(key=lambda hit:(-hit.score, hit.record.key))
    return Selection(tuple(ranked[:query.limit]), {'rejected':rejected})


def decision_metrics(query, selected, tuning):
    results = []
    for offer in selected.playback_packages:
        metadata = offer.alignment_basis
        reliability = metadata.get('inspection_support')
        tests = metadata.get('checks',0)
        if reliability is None:
            continue
        interval = 1.96 * ((reliability*(1-reliability)/(tests+4))**.5)
        results.append({'record':offer.record.key,'evidence_floor':round(max(0,reliability-interval),5),
                        'evidence_ceiling':round(min(1,reliability+interval),5), 'checks':tests})
    return {'inspection_intervals':results,'without_clearance':selected.package_summary.get('rejected',0)}




def final_policy(query, chosen):
    from dataclasses import replace

    requested = query.playback_settings.get('fps')
    clock_tolerance = query.playback_settings.get('max_drift_ms',180)
    containers = {}
    traced = []
    for examination in chosen.playback_packages:
        package = examination.record.subtitle_parameters
        declared = package.get('fps')
        drift = package.get('drift_ms',0)
        frame_delta = abs(declared-requested) if declared and requested is not None else None
        accepted = abs(drift)<=clock_tolerance and (frame_delta is None or frame_delta<=.05)
        container = package.get('container','')
        if accepted:
            containers[container] = containers.get(container,0)+1
        alignment = {'requires_resync':not accepted,'frames_displaced':round(drift*declared/1000,4) if declared else None,
                     'caption_container':container,'frame_rate_difference':round(frame_delta,4) if frame_delta is not None else None,
                     'requested_language':query.playback_settings.get('language','')}
        traced.append(replace(examination,alignment_basis=examination.alignment_basis | {'synchronization':alignment}))
    return replace(chosen,playback_packages=tuple(traced),package_summary=chosen.package_summary | {
        'synchronized_files_by_container':containers,'unsynchronized':len(traced)-sum(containers.values())})
