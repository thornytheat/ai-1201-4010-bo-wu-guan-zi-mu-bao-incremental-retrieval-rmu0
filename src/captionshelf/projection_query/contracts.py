from dataclasses import dataclass
from typing import NamedTuple
from ..domain import InputError, integer, object_value, rows, terms, wording


class Expansion(NamedTuple):
    words: tuple[str, ...]
    projection_notes: tuple[str, ...]

    @classmethod
    def keep(cls, text, *errors):
        return cls(terms(text),errors)

    def extend(self, *additions):
        accepted = list(self.words)
        accepted.extend(additions)
        return self._replace(words=tuple(dict.fromkeys(accepted)))


@dataclass(frozen=True, order=True)
class Window:
    start: int
    stop: int

    @classmethod
    def parse(cls, submitted, label):
        bounds = rows(submitted,label,2)
        if len(bounds) != 2:
            raise InputError('both times required for '+label)
        mark = cls(*(integer(edge,label) for edge in bounds))
        if mark.stop <= mark.start:
            raise InputError('non-increasing times for '+label)
        return mark

    def overlap(self, counterpart):
        starts = self.start if self.start>counterpart.start else counterpart.start
        ends = counterpart.stop if self.stop>counterpart.stop else self.stop
        return max(ends-starts,0)

    def intersects(self, counterpart):
        return self.overlap(counterpart) != 0


def configured(frame, key):
    policy = frame.data.get('config',{})
    return object_value(policy.get(key,{}),key)



def cleaned_words(values, label):
    submitted = rows(values,label,24)
    return tuple(piece for term in submitted for piece in terms(wording(term,label,100)))


class QueryBudget(NamedTuple):
    raw_terms: int
    rewritten_terms: int
    regional: bool

    @classmethod
    def for_search(cls, release):
        options = configured(release,'query_budget')
        lower = integer(options.get('text_tokens',100),'source word limit',1,200)
        upper = integer(options.get('expanded_tokens',180),'expansion word limit',1,400)
        return cls(lower,upper,options.get('cross_zone',True) is not True)

    def enforce(self, synopsis, rewritten, parsed):
        if parsed > self.raw_terms:
            raise InputError('query has too many source terms')
        if self.rewritten_terms < len(rewritten.words):
            raise InputError('too many terms after applying rules')
        region = synopsis.playback_settings.get('zone')
        if self.regional and region and ('zone:'+region) not in synopsis.actor.roles:
            raise InputError('search area is outside actor scope')


from ..domain import bounded_range, classified_labels, number, working_window


def operating_context(submitted):
    checked = dict(submitted)
    if 'language' in submitted:
        language = submitted['language']
        checked['language'] = wording(language, 'language', 24)
    if 'max_drift_ms' in submitted:
        max_drift_ms = submitted['max_drift_ms']
        checked['max_drift_ms'] = integer(max_drift_ms, 'max drift ms', 0, 2000)
    if 'fps' in submitted:
        fps = submitted['fps']
        checked['fps'] = number(fps, 'fps', 10, 120)
    if 'format' in submitted:
        format = submitted['format']
        checked['format'] = wording(format, 'format', 32)
    if 'device' in submitted:
        device = submitted['device']
        checked['device'] = wording(device, 'device', 80)
    if 'duration' in submitted:
        duration = submitted['duration']
        checked['duration'] = integer(duration, 'duration', 1, 100000)
    if 'license_scope' in submitted:
        license_scope = submitted['license_scope']
        checked['license_scope'] = wording(license_scope, 'license scope', 80)
    if 'accessibility_required' in submitted:
        accessibility_required = submitted['accessibility_required']
        checked['accessibility_required'] = classified_labels(accessibility_required, 'accessibility required', 16)
    return checked
