"""Strikes in the data folder (docs/OPERATIONS.md): <data>/strikes.json, written whole and renamed into
place so a crash never leaves half a file. A local record like upgrade.json, not a journal event: it
says how often the container broke on a piece of work, not what the work is. A damaged file is read as
empty, which only means a broken job gets three more tries."""
import json
import os

from smpldoc.domain.strikes import Strikes

NAME = "strikes.json"


class FileStrikes(Strikes):
    def __init__(self, data_dir):
        super().__init__()
        self.path = os.path.join(data_dir, NAME)
        try:
            with open(self.path, encoding="utf-8") as f:
                counts = json.load(f)
            if isinstance(counts, dict):
                self._counts = {str(k): int(v) for k, v in counts.items() if isinstance(v, int) and not isinstance(v, bool)}
        except (OSError, ValueError):
            pass

    def _saved(self):
        tmp = self.path + ".tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(self._counts, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
