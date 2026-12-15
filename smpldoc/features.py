"""Each feature's own version, from features.json next to this file (docs/decisions/0004). The container
has one version; each feature inside it has its own, raised whenever that feature's files change, so a
release says exactly which parts changed. scripts/check_features.py keeps the file honest."""
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def versions() -> dict:
    """{feature id: version} for every feature in the image, in id order."""
    data = json.loads((Path(__file__).with_name("features.json")).read_text(encoding="utf-8"))
    return {name: f["version"] for name, f in sorted(data["features"].items())}
