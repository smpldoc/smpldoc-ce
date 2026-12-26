"""Search over the full text of every document (docs/ASK_AI.md): one SQLite file beside the database, with SQLite's own
full-text search.

It is only a copy: the bundles and originals hold the text, and `reindex` makes this file again from them. So it is not
in the journal, an older version ignores it, and losing it loses nothing. Every query carries the company id, and an
operator's words are always quoted, never read as search syntax."""
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass

FILE = "index.db"
MAX_TEXT = 1_000_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS doc (
  id TEXT PRIMARY KEY, company_id TEXT NOT NULL, job_id TEXT NOT NULL, filename TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS doc_job ON doc (company_id, job_id);
CREATE VIRTUAL TABLE IF NOT EXISTS body USING fts5(id UNINDEXED, text, tokenize = "unicode61 remove_diacritics 2");
"""


@dataclass(frozen=True)
class Hit:
    doc_id: str
    job_id: str
    filename: str
    snippet: str = ""


def _query(words) -> str:
    return " ".join('"' + w.replace('"', '""') + '"*' for w in (words or "").split()[:8] if any(c.isalnum() for c in w))


class TextIndex:
    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, FILE)

    def _open(self):
        fresh = not os.path.exists(self.path)
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            db.executescript(SCHEMA)
            if fresh:
                os.chmod(self.path, 0o600)
        except BaseException:
            db.close()
            raise
        return db

    def repair(self) -> None:
        """Take away a file that is not a sound database, so the next document starts a new one. A sound one stays."""
        if not os.path.exists(self.path):
            return
        try:
            with closing(self._open()) as db:
                sound = db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        except sqlite3.OperationalError:  # busy or no room: not damaged
            raise
        except sqlite3.DatabaseError:
            sound = False
        if not sound:
            os.unlink(self.path)

    def put(self, company_id, job_id, doc_id, filename, text) -> None:
        """Add a document, or replace it: reading a job again changes nothing twice."""
        with closing(self._open()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM body WHERE id = ?", (doc_id,))
            db.execute("INSERT OR REPLACE INTO doc VALUES (?,?,?,?)", (doc_id, company_id, job_id, filename))
            db.execute("INSERT INTO body (id, text) VALUES (?,?)", (doc_id, text[:MAX_TEXT]))
            db.execute("COMMIT")

    def search(self, company_id, words, limit=200) -> list:
        """The documents that hold every word, best match first. A word also finds longer ones that start with it."""
        query = _query(words)
        if not query or not os.path.exists(self.path):
            return []
        with closing(self._open()) as db:
            return [Hit(*r) for r in db.execute(
                "SELECT d.id, d.job_id, d.filename, snippet(body, 1, '', '', ' … ', 24) FROM body JOIN doc d ON d.id = body.id "
                "WHERE body MATCH ? AND d.company_id = ? ORDER BY rank LIMIT ?", (query, company_id, limit))]

    def text(self, company_id, doc_id):
        """A document's text, or None when it is not here."""
        if not os.path.exists(self.path):
            return None
        with closing(self._open()) as db:
            row = db.execute("SELECT body.text FROM body JOIN doc d ON d.id = body.id WHERE d.company_id = ? AND d.id = ?",
                             (company_id, doc_id)).fetchone()
            return row[0] if row else None
