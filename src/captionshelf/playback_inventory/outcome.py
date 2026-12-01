from dataclasses import dataclass
from ..domain import InputError, integer, number, wording
from .contracts import Instruction, identifier, integral


@dataclass(frozen=True)
class PlaybackAsset:
    package: str
    licence: str
    format: str
    frames_per_second: float
    offset_ms: int

    @classmethod
    def validate(cls, record):
        asset = identifier(record,'asset_ref')
        rights = identifier(record,'license_ref')
        medium = identifier(record,'container')
        frames = number(record.subtitle_parameters.get('fps',0),'package frame rate', 10, 120)
        drift = integer(record.subtitle_parameters.get('drift_ms',0),'subtitle offset',-100000,100000)
        if not (asset and rights and medium):
            raise InputError('asset or rights manifest incomplete')
        return cls(asset,rights,medium,frames,drift)


def screen_record(query, record):
    """Apply the manifest/format/sync gate to one ranked record.

    Returns ``(candidate_dict, None)`` for a releasable package or
    ``(None, reason_code)`` when it must be skipped.  Shared by the single
    playback decision and the multi-film checklist so both workflows judge a
    package by identical rules.
    """
    format_ = wording(query.playback_settings.get('format', ''), 'required caption format', 32)
    fps = query.playback_settings.get('fps')
    if fps is not None:
        fps = number(fps, 'playback frame rate', 10, 120)
    sync_limit = integer(query.playback_settings.get('max_drift_ms', 180), 'maximum synchronization offset', 0, 2000)
    try:
        asset = PlaybackAsset.validate(record)
    except InputError:
        return None, 'incomplete-asset'
    if format_ and asset.format != format_:
        return None, 'unsupported-format'
    if (fps and abs(fps-asset.frames_per_second) > .05) or abs(asset.offset_ms) > sync_limit:
        return None, 'requires-timecode-resynchronisation'
    return {'id': record.key, 'package': asset.package, 'license': asset.licence,
            'license_until': record.until, 'format': asset.format, 'drift_ms': asset.offset_ms,
            'fps': asset.frames_per_second}, None


def issue(query, selection):
    candidates = []
    skipped = []
    for hit in selection.playback_packages:
        candidate, reason = screen_record(query, hit.record)
        if candidate is None:
            skipped.append(reason)
            continue
        candidates.append(candidate)
    if not candidates:
        return Instruction.manual('request-playback-copy-verification', exclusions=sorted(set(skipped)))
    return Instruction('release-caption-package', tuple(candidates), ('confirm-language-on-preview',),
                       details={'checked_packages':len(candidates)+len(skipped)})


def checks_for(instruction):
    formats = {}
    limit = None
    largest_offset = 0
    for item in instruction.items:
        formats.setdefault(item['format'],[]).append(item['package'])
        largest_offset = max(largest_offset,abs(item['drift_ms']))
        cutoff = item['license_until']
        limit = cutoff if limit is None else min(cutoff,limit)
    return {'formats':formats,'earliest_licence_cutoff':limit,'largest_offset_ms':largest_offset}




def ops_check(brief, items):
    attempts = []
    for package in items:
        fps = package['fps']
        drift = package['drift_ms']
        attempts.append({'package_ref':package['package'],'frame_offset':round(drift*fps/1000,3),
                         'players_can_read':package['format']==brief.get('format',package['format']),
                         'latest_exhibition_at':package['license_until']-brief.get('duration',1)})
    return {'sync_review':attempts,'required_language':brief.get('language',''),
            'licensed_packages':len({entry['license'] for entry in items})}
