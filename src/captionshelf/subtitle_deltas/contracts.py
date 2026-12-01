from collections import namedtuple
from ..domain import InputError, CaptionAsset, integer, object_value, rows, wording


class Mutation(namedtuple('MutationTuple','key action recorded raw')):
    __slots__ = ()

    @classmethod
    def decode(cls, event):
        raw = object_value(event,'change envelope')
        payload = object_value(raw.get('record', {}),'record in change')
        verb = raw.get('action')
        if verb not in ['upsert','withdraw']:
            raise InputError('unknown publication action')
        identity = wording(raw.get('id',payload.get('id','')),'record reference',80)
        instant = integer(raw.get('at',payload.get('updated',0)),'change timestamp')
        if not identity:
            raise InputError('empty record reference')
        if verb=='withdraw':
            return cls(identity,verb,instant,payload)
        if payload.get('id') not in (None,identity):
            raise InputError('record id conflicts with change envelope')
        committed = dict(payload,id=identity,updated=instant)
        committed = validated_record(committed)
        return cls(identity,verb,instant,committed)


def catalogue(raw):
    normalized, refused = [], []
    incoming = enumerate(rows(raw,'incoming cards'),1)
    for ordinal, card in incoming:
        try:
            normalized.append(validated_record(card))
        except InputError as exc:
            refused.append('row {}: {}'.format(ordinal,exc))
    return normalized,refused


def patch_options(active, edit):
    def strip(key, value):
        return edit[key] if key in edit else active.get(key,value)
    flags = {category:rows(strip(category,[]),category) for category in
             ('rules','holds','signals','exposures','campaigns')}
    flags.update(config=object_value(strip('config',{}),'config'))
    return flags


from ..domain import bounded_range, classified_labels, number, working_window


def catalogue_metadata(submitted):
    checked = {key:value for key,value in submitted.items() if not key.startswith('_')}
    if 'language' in submitted:
        language = submitted['language']
        checked['language'] = wording(language, 'language', 24)
    if 'program' in submitted:
        program = submitted['program']
        checked['program'] = wording(program, 'program', 160)
    if 'asset_ref' in submitted:
        asset_ref = submitted['asset_ref']
        checked['asset_ref'] = wording(asset_ref, 'asset ref', 120)
    if 'license_ref' in submitted:
        license_ref = submitted['license_ref']
        checked['license_ref'] = wording(license_ref, 'license ref', 120)
    if 'container' in submitted:
        container = submitted['container']
        checked['container'] = wording(container, 'container', 32)
    if 'fps' in submitted:
        fps = submitted['fps']
        checked['fps'] = number(fps, 'fps', 10, 120)
    if 'drift_ms' in submitted:
        drift_ms = submitted['drift_ms']
        checked['drift_ms'] = integer(drift_ms, 'drift ms', -100000, 100000)
    if 'devices' in submitted:
        devices = submitted['devices']
        checked['devices'] = classified_labels(devices, 'devices', 20)
    if 'quality' in submitted:
        quality = submitted['quality']
        checked['quality'] = number(quality, 'quality', 0, 1)
    if 'checks' in submitted:
        checks = submitted['checks']
        checked['checks'] = integer(checks, 'checks', 0, 2000)
    if 'license_scope' in submitted:
        license_scope = submitted['license_scope']
        checked['license_scope'] = wording(license_scope, 'license scope', 80)
    if 'accessibility' in submitted:
        accessibility = submitted['accessibility']
        checked['accessibility'] = classified_labels(accessibility, 'accessibility', 20)
    return checked


def validated_record(raw):
    parsed = CaptionAsset.parse(raw)
    return dict(raw, **{'meta':catalogue_metadata(parsed.subtitle_parameters)})
