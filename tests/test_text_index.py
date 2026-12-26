"""The full-text index (docs/ASK_AI.md): a copy beside the database that can be damaged or lost and made again."""
import io
import os
import stat
import tempfile
import unittest

from smpldoc.adapters.text_index import FILE, MAX_TEXT, TextIndex
from smpldoc.config import load
from smpldoc.domain.models import NewDocument
from smpldoc.main import _files, _open, main


class TextIndexTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.index = TextIndex(self.data)

    def found(self, words, company="c1"):
        return [h.doc_id for h in self.index.search(company, words)]

    def test_nothing_is_made_by_only_looking(self):
        self.assertEqual((self.found("tape"), self.index.text("c1", "d1")), ([], None))
        self.assertEqual(os.listdir(self.data), [])

    def test_a_document_put_again_is_replaced_and_the_file_is_private(self):
        self.index.put("c1", "j1", "d1", "a.pdf", "old words")
        self.index.put("c1", "j1", "d1", "a.pdf", "new words")
        self.assertEqual((self.found("words"), self.found("old")), (["d1"], []))
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.data, FILE)).st_mode), 0o600)

    def test_every_word_must_be_there_and_a_word_finds_longer_ones(self):
        self.index.put("c1", "j1", "d1", "a.pdf", "Forty cartons of tape")
        self.index.put("c1", "j2", "d2", "b.pdf", "Tape measure")
        self.assertEqual((self.found("carton tape"), sorted(self.found("TAPE")), self.found("carton measure")), (["d1"], ["d1", "d2"], []))
        self.assertEqual((self.found(""), self.found("--- !"), self.found("tape", "c2")), ([], [], []))

    def test_a_very_long_document_is_kept_up_to_the_limit(self):
        self.index.put("c1", "j1", "d1", "a.txt", "x" * (MAX_TEXT + 5))
        self.assertEqual(len(self.index.text("c1", "d1")), MAX_TEXT)


class ReindexTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.env = {"SMPLDOC_DATA_DIR": self.data}
        config = load(self.env, need_relay=False)
        store = _open(config)
        self.company = store.add_company("acme", "Acme").id
        key = _files(config, self.env)[0].put(self.company, b"Forty cartons of tape")
        self.job, _ = store.create_job(self.company, "m1", "s@x.test", "Hi", "r", "received",
                                       [NewDocument("a.txt", "text/plain", key, 21), NewDocument("gone.txt", "text/plain", "0" * 64, 1)])
        store.close()

    def reindex(self):
        out, err = io.StringIO(), io.StringIO()
        return main(["reindex"], self.env, out=out, err=err), out.getvalue() + err.getvalue()

    def test_a_lost_index_is_made_again_from_the_originals(self):
        self.assertEqual(self.reindex(), (0, "indexed 2 documents\n"))
        self.assertEqual([h.job_id for h in TextIndex(self.data).search(self.company, "carton")], [self.job.id])

    def test_a_damaged_index_is_made_again(self):
        path = os.path.join(self.data, FILE)
        with open(path, "wb") as f:
            f.write(b"not a database " * 500)
        self.assertEqual(self.reindex(), (0, "indexed 2 documents\n"))
        self.assertEqual([h.job_id for h in TextIndex(self.data).search(self.company, "carton")], [self.job.id])


if __name__ == "__main__":
    unittest.main()
