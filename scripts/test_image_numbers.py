"""Tests for image_numbers.py: the image's size, layers, packages, known vulnerabilities and start time,
as a table in the CI run summary (docs/decisions/0005-how-the-image-is-built.md)."""
import json
import os
import tempfile
import unittest

import image_numbers as numbers


class ImageNumbersTest(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)

    def file(self, name, data):
        path = os.path.join(self._d.name, name)
        with open(path, "w") as f:
            json.dump(data, f)
        return path

    def test_counts_packages_and_vulnerabilities_by_severity_and_fix(self):
        sbom = self.file("sbom.json", {"components": [{"name": "a"}, {"name": "b"}, {"name": "c"}]})
        vulns = self.file("vulns.json", {"Results": [
            {"Vulnerabilities": [{"Severity": "HIGH", "FixedVersion": "1.2"}, {"Severity": "LOW", "FixedVersion": ""}]},
            {"Vulnerabilities": None},
            {"Vulnerabilities": [{"Severity": "MEDIUM"}, {"Severity": "CRITICAL", "FixedVersion": "2"}]},
        ]})
        self.assertEqual(numbers.packages(sbom), 3)
        self.assertEqual(numbers.vulnerabilities(vulns),
                         ({"CRITICAL": 1, "HIGH": 1, "MEDIUM": 1, "LOW": 1, "UNKNOWN": 0}, 2))

    def test_the_table_has_every_number(self):
        sbom = self.file("sbom.json", {"components": [{}] * 120})
        vulns = self.file("vulns.json", {"Results": []})
        table = numbers.table(size=187_654_321, layers=9, sbom=sbom, vulns=vulns, start=2.4)
        self.assertIn("| Image size | 187.7 MB |", table)
        self.assertIn("| Layers | 9 |", table)
        self.assertIn("| Packages (SBOM) | 120 |", table)
        self.assertIn("| Known vulnerabilities | 0 critical, 0 high, 0 medium, 0 low (0 with a fix) |", table)
        self.assertIn("| Seconds to healthy | 2.4 |", table)

    def test_main_appends_to_the_summary_and_tolerates_a_missing_file(self):
        summary = os.path.join(self._d.name, "summary.md")
        code = numbers.main(["--size", "1000000", "--layers", "3", "--sbom", "/nope", "--vulns", "/nope", "--start", "1"],
                            env={"GITHUB_STEP_SUMMARY": summary})
        self.assertEqual(code, 0)
        text = open(summary).read()
        self.assertIn("### Image numbers", text)
        self.assertIn("| Packages (SBOM) | unknown |", text)
        self.assertIn("| Known vulnerabilities | unknown |", text)

    def test_bad_usage(self):
        self.assertEqual(numbers.main(["--size", "x"], env={}), 2)
        self.assertEqual(numbers.main([], env={}), 2)


if __name__ == "__main__":
    unittest.main()
