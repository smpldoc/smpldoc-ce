"""Each feature in the image has its own version, status and one-line description in smpldoc/features.json
(CONTRIBUTING.md, "Features and versions"). scripts/check_features.py checks the registry against the files;
this checks the register itself and what the app does with it."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from smpldoc import features
from smpldoc.main import main
from smpldoc.metrics import Metrics

ROOT = Path(__file__).resolve().parent.parent


class FeatureVersionsTest(unittest.TestCase):
    def test_versions_are_read_from_the_registry_in_id_order(self):
        v = features.versions()
        self.assertEqual(list(v), sorted(v))
        self.assertRegex(v["runner"], r"^\d+\.\d+\.\d+$")
        self.assertIn("webhook", v)
        registry = json.loads((ROOT / "smpldoc" / "features.json").read_text())["features"]
        self.assertEqual(v, {name: f["version"] for name, f in registry.items()})

    def test_every_feature_has_a_version_and_a_one_line_description(self):
        data = json.loads((ROOT / "smpldoc" / "features.json").read_text())
        for name, f in data["features"].items():
            self.assertEqual(set(f), {"version", "description", "paths"}, name)
            self.assertRegex(f["description"], r"^\S[^\n]{9,119}$", f"{name}: one line of 10 to 120 characters")

    def test_the_contributing_guide_explains_the_register(self):
        guide = (ROOT / "CONTRIBUTING.md").read_text()
        self.assertIn("## Features and versions", guide)
        self.assertIn("smpldoc/features.json", guide)
        self.assertIn("python scripts/check_features.py --base origin/main", guide)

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
