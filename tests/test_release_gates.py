"""The image job in CI is part of the release gate. These static checks keep its steps from being
quietly removed. The steps themselves run in CI against the real image."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()
CONTAINER_JOB = WORKFLOW[WORKFLOW.index("\n  container:"):]


def job(name):
    start = WORKFLOW.index(f"\n  {name}:")
    nxt = re.search(r"\n  [a-z_-]+:\n", WORKFLOW[start + 1:])
    return WORKFLOW[start:start + 1 + nxt.start()] if nxt else WORKFLOW[start:]


class ImageJobTest(unittest.TestCase):
    def test_the_image_is_scanned_by_a_pinned_scanner(self):
        self.assertRegex(CONTAINER_JOB, r"trivy@sha256:[0-9a-f]{64}")
        self.assertIn("--severity HIGH,CRITICAL", CONTAINER_JOB)
        self.assertIn("--exit-code 1", CONTAINER_JOB)

    def test_spin_down_then_up_on_the_same_volume_keeps_the_data(self):
        # Start, write, stop, start again on the same volume, and read it back.
        starts = [m.start() for m in re.finditer(r"docker run -d --name smpldoc\b|start_smpldoc\b", CONTAINER_JOB)]
        self.assertGreaterEqual(len(starts), 2, "the container must be started twice on the same volume")
        self.assertRegex(CONTAINER_JOB, r"docker (stop|rm -f?) smpldoc")
        self.assertRegex(CONTAINER_JOB, r"python -m smpldoc jobs ci")  # exits 0 only if the company survived

    def test_a_software_bill_of_materials_is_made_and_kept(self):
        self.assertIn("--format cyclonedx", CONTAINER_JOB)
        self.assertRegex(CONTAINER_JOB, r"actions/upload-artifact@[0-9a-f]{40}")
        self.assertIn("sbom", CONTAINER_JOB.lower())

    def test_the_image_is_run_end_to_end(self):
        # Mail in, a rule, the portal, a restart and clean logs, against the image just built.
        self.assertIn("scripts/image_smoke.py smpldoc-ce:ci", CONTAINER_JOB)

    def test_the_job_never_publishes_or_uses_secrets(self):
        # Publishing is a separate step on a version tag (feature container-release), not this job. The only
        # secrets are the optional Docker Hub login that pulls the base image (decision 0007).
        self.assertNotRegex(CONTAINER_JOB, r"docker push|packages:\s*write")
        self.assertEqual(set(re.findall(r"secrets\.([A-Z_]+)", CONTAINER_JOB)), {"DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN"})


class WeeklyScanTest(unittest.TestCase):
    """The released image is scanned again each week, because new vulnerabilities are found after a release."""

    def test_it_runs_weekly_and_only_the_scan_runs_then(self):
        self.assertRegex(WORKFLOW, r"schedule:\n\s+- cron: \"[0-9]+ [0-9]+ \* \* [0-6]\"")
        for name in ("check", "container", "kubernetes"):
            self.assertIn("if: github.event_name != 'schedule'", job(name), name)
        self.assertIn("github.event_name == 'schedule'", job("released-image"))

    def test_a_weekly_run_never_cancels_a_run_for_main(self):
        self.assertIn("github.event_name == 'schedule' && 'weekly'", WORKFLOW)

    def test_it_scans_the_image_users_are_told_to_run_on_both_platforms(self):
        scan = job("released-image")
        self.assertIn("compose.yaml", scan)
        self.assertRegex(scan, r"trivy@sha256:[0-9a-f]{64}")
        self.assertIn("--severity HIGH,CRITICAL --ignore-unfixed --exit-code 1", scan)
        self.assertIn("linux/amd64", scan)
        self.assertIn("linux/arm64", scan)
        self.assertNotRegex(scan, r"permissions:|write|secrets\.")


class KubernetesJobTest(unittest.TestCase):
    """The Kubernetes example is applied to a throwaway cluster on every pull request."""

    def test_the_example_runs_on_a_real_cluster_under_the_restricted_standard(self):
        kube = job("kubernetes")
        self.assertIn("kind create cluster", kube)
        self.assertIn("kind load docker-image smpldoc-ce:ci", kube)
        self.assertIn("kubectl apply -k tests/kubernetes", kube)
        self.assertIn("kubectl -n smpldoc rollout status", kube)

    def test_it_checks_the_lockdown_and_that_data_survives_a_new_pod(self):
        kube = job("kubernetes")
        self.assertIn("id -u", kube)
        self.assertIn("root filesystem is writable", kube)
        self.assertIn("add-company ci", kube)
        self.assertIn("kubectl -n smpldoc delete pod", kube)
        self.assertIn("python -m smpldoc jobs ci", kube)
        self.assertIn("port-forward", kube)


if __name__ == "__main__":
    unittest.main()
