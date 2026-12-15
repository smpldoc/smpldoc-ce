"""Each feature in the image has its own version (docs/decisions/0004-features-versioned-on-their-own.md).
scripts/check_features.py checks the registry against the files; this checks what the app does with it."""
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from smpldoc import features
from smpldoc.main import main
from smpldoc.metrics import Metrics

ROOT = Path(__file__).resolve().parent.parent
ROW = re.compile(r"^\| ([a-z0-9-]+) \| [^|]+ \| (planned|building|built) \|", re.MULTILINE)


class FeatureVersionsTest(unittest.TestCase):
    def test_versions_are_read_from_the_registry_in_id_order(self):
        v = features.versions()
        self.assertEqual(list(v), sorted(v))
        self.assertRegex(v["runner"], r"^\d+\.\d+\.\d+$")
        self.assertIn("webhook", v)

    def test_every_versioned_feature_is_a_row_in_the_register_with_the_same_status(self):
        register = dict(ROW.findall((ROOT / "docs" / "FEATURES.md").read_text()))
        data = json.loads((ROOT / "smpldoc" / "features.json").read_text())
        for name, f in data["features"].items():
            self.assertIn(name, register, f"{name} is versioned but has no row in docs/FEATURES.md")
            self.assertEqual(register[name], f["status"], f"{name}: status differs from docs/FEATURES.md")

    def test_status_lists_each_features_version(self):
        out, err = io.StringIO(), io.StringIO()
        env = {"SMPLDOC_DATA_DIR": tempfile.mkdtemp()}
        self.assertEqual(main(["status"], env, out=out, err=err), 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue())["features"], features.versions())

    def test_metrics_show_each_features_version(self):
        m = Metrics(clock=lambda: 0, version="1", waiting=lambda: None, features={"webhook": "0.2.0", "runner": "1.0.0"})
        m.collected(SimpleNamespace())
        text = m.render()
        self.assertIn('smpldoc_feature_info{feature="webhook",version="0.2.0"} 1', text)
        self.assertIn('smpldoc_feature_info{feature="runner",version="1.0.0"} 1', text)


if __name__ == "__main__":
    unittest.main()
