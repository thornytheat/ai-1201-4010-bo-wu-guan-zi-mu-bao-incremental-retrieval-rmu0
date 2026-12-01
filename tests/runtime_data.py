from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from captionshelf.domain import ScreenArchivist, SubtitleView, CaptionRevision, canonical
from captionshelf.engine import PlaybackDesk, fixture_at, sample_actor
from captionshelf.projection_query.service import prepare
from captionshelf.subtitle_deltas.service import resolve
from captionshelf.script_postings.service import retrieve
from captionshelf.usage_rights.service import filter_records
from captionshelf.sync_order.service import rank


class CaseData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = Path(__file__).resolve().parents[1] / 'sample_data' / 'screen_captions.json'
        cls.demo = fixture_at(fixture)

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / 'ops.sqlite'
        self.desk = PlaybackDesk(self.path, lambda:self.demo['clock'])
        self.desk.seed(self.demo)
        self.actor = sample_actor(self.demo)
        self.request = deepcopy(self.demo['request'])
        self.frame, _ = self.desk.store.frame(self.demo['clock'])
        self.query = prepare(self.request,self.actor,self.frame,self.demo['clock'])
        self.source = resolve(self.frame,self.query)
        self.admitted, self.denials = filter_records(self.query,self.source,self.frame)
        self.offers = retrieve(self.query,self.source,self.admitted,self.frame)
        self.choice = rank(self.query,self.offers,self.source,self.frame)

    def with_state(self, **settings):
        original = self.frame
        state = deepcopy(original.data)
        state.update(settings)
        return SubtitleView(CaptionRevision(original.subtitle_release.cursor,original.subtitle_release.generation,original.subtitle_release.digest),state)

    def public_json(self, value):
        return canonical(value)
