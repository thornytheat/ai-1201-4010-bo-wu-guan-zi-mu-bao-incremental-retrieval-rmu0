from collections import Counter
from ..domain import number, terms
from .contracts import Evidence, Lexicon


def shingles(words):
    for term in words:
        padded = '^' + term + '$'
        for step in range(len(padded)-2):
            yield padded[step:step+3]


def similarity(a, b):
    union = sum((a | b).values())
    return sum((a & b).values()) / union if union else 0.0


def language_factor(record, language):
    actual = record.subtitle_parameters.get('language', '')
    if not isinstance(actual, str):
        return 0
    if not language or actual == language:
        return 1.0
    if actual and actual.partition('-')[0] == language.partition('-')[0]:
        return .8
    return 0


def search(query, source, config):
    sought = Counter(shingles(query.script_terms))
    threshold = number(config.get('min_similarity', .12), 'subtitle similarity', 0, 1)
    requested = query.playback_settings['language']
    identified = []
    for record in source.records:
        support = language_factor(record, requested)
        if not support:
            continue
        identity = tuple(terms(str(record.subtitle_parameters.get('program',''))))
        document = Lexicon.build(record)
        comparison = Counter(shingles((*identity, *document.labels)))
        jaccard = similarity(sought, comparison)
        found = set(query.script_terms) & (set(identity) | set(document.labels))
        if not found and (not sought or jaccard < threshold):
            continue
        strength = support * (jaccard + len(found) / max(1, len(query.script_terms)))
        identified.append(Evidence('caption-trigram', strength, {'language_fit':support,'jaccard':jaccard,
                                  'matched':sorted(found)}).offer(record))
    return identified


def inspect_recall(query, source, options):
    asked = query.playback_settings.get('language', '')
    counts = {'exact':0,'language-family':0,'different':0}
    shingles_by_lang = {}
    for rec in source.records:
        pair = language_factor(rec,asked)
        family = 'exact' if pair == 1 else 'language-family' if pair else 'different'
        counts[family] += 1
        name = rec.subtitle_parameters.get('language','')
        if isinstance(name,str) and pair:
            shingles_by_lang.setdefault(name,set()).update(shingles(Lexicon.build(rec).labels))
    keys = set(shingles(query.script_terms))
    terms_coverage = {lang:len(keys&known) for lang,known in shingles_by_lang.items()}
    return {'language_matches':counts,'request_trigrams':len(keys),'trigram_overlap':terms_coverage}


def inspection_depth(release, sample):
    wanted = sample.playback_settings.get('language','')
    origins = {package.subtitle_parameters.get('language','') for package in release.records
               if language_factor(package,wanted)>0}
    return {'compatible_language_count':len(origins),'accepted_locales':sorted(origins),
            'base_language':wanted.partition('-')[0]}
