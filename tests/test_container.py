"""Static hardening checks for the image and the example compose file. CI also builds the image,
scans it, and runs it with these same settings."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text()
COMPOSE = (ROOT / "compose.yaml").read_text()


class DockerfileTest(unittest.TestCase):
    def test_base_image_is_pinned_by_digest(self):
        self.assertRegex(DOCKERFILE, r"(?m)^FROM \S+@sha256:[0-9a-f]{64}")

    def test_runs_as_a_non_root_user(self):
        users = re.findall(r"(?m)^USER (\S+)", DOCKERFILE)
        self.assertTrue(users)
        self.assertNotIn(users[-1].split(":")[0], {"root", "0"})

    def test_has_a_healthcheck_and_no_remote_downloads(self):
        self.assertIn("HEALTHCHECK", DOCKERFILE)
        self.assertNotRegex(DOCKERFILE, r"(?mi)^ADD\s+https?://")
        self.assertNotRegex(DOCKERFILE, r"(curl|wget)[^\n]*\|")

    def test_applies_os_security_fixes_and_installs_only_the_readers(self):
        # The upstream image can lag Debian's security fixes; the scan gate fails on any fixable HIGH.
        self.assertRegex(DOCKERFILE, r"apt-get update && [^\n]*apt-get upgrade -y")
        # The only packages added are the programs that read PDFs and images (issue #9). Anything more
        # needs its own issue and a change here.
        installs = re.findall(r"apt-get (?:-\S+ )*install ((?:-\S+ )*)([^\\\n&]*)", DOCKERFILE)
        self.assertEqual(len(installs), 1, installs)
        flags, packages = installs[0]
        self.assertIn("--no-install-recommends", flags)
        self.assertEqual(sorted(packages.split()), ["poppler-utils", "tesseract-ocr", "tesseract-ocr-eng"])
        self.assertIn("rm -rf /var/lib/apt/lists/*", DOCKERFILE)

    def test_bakes_in_no_secrets_and_no_public_only_defaults(self):
        self.assertNotRegex(DOCKERFILE, r"(?i)(TOKEN|SECRET|PASSWORD|KEY)\s*=\s*\S")

    def test_dockerignore_keeps_the_context_small(self):
        ignore = (ROOT / ".dockerignore").read_text()
        for entry in (".git", "tests", "docs", "secrets"):
            self.assertIn(entry, ignore)


class ComposeTest(unittest.TestCase):
    def test_container_is_locked_down(self):
        for needle in ("read_only: true", "no-new-privileges:true", "cap_drop:", "- ALL", "pids_limit:", "mem_limit:"):
            self.assertIn(needle, COMPOSE)
        self.assertNotIn("privileged", COMPOSE)
        self.assertNotIn("docker.sock", COMPOSE)
        self.assertNotRegex(COMPOSE, r"network_mode:\s*host")

    def test_an_init_process_passes_on_signals_and_reaps_the_reader_programs(self):
        self.assertRegex(COMPOSE, r"(?m)^\s+init: true$")

    def test_published_port_is_loopback_only_by_default(self):
        for port in re.findall(r"(?m)^\s*-\s*\"?([^\s\"]*\d+:\d+)\"?\s*$", COMPOSE):
            self.assertTrue(port.startswith("127.0.0.1:"), port)

    def test_no_token_is_set_in_the_compose_file(self):
        # `link` saves the token on the data volume (docs/SELF_HOST.md); nobody copies one by hand.
        self.assertNotRegex(COMPOSE, r"SMPLDOC_RELAY_TOKEN(_FILE)?\s*:")
        self.assertRegex(COMPOSE, r"(?m)^\s*- smpldoc-data:/data\s*$")
        self.assertIn("secrets/", (ROOT / ".gitignore").read_text())

    def test_a_stop_leaves_time_to_finish_the_current_step(self):
        # docs/UPGRADES.md: an upgrade stops the old container. Docker's 10-second default can cut off a
        # long OCR step; the journal makes that safe, but finishing it is a cleaner handover.
        self.assertRegex(COMPOSE, r"(?m)^\s+stop_grace_period: 60s$")

    def test_the_relay_address_is_required_never_defaulted(self):
        # No outbound call except to a service the operator configured.
        self.assertIn("${SMPLDOC_RELAY_URL:?", COMPOSE)

    def test_logs_cannot_fill_the_disk(self):
        # Docker keeps container logs forever by default; a busy or failing container would fill the host.
        self.assertRegex(COMPOSE, r'max-size: "\d+m"')
        self.assertRegex(COMPOSE, r'max-file: "\d+"')


AWS_COMPOSE = (ROOT / "deploy" / "aws" / "compose.yaml").read_text()


class AwsComposeTest(unittest.TestCase):
    def test_container_is_locked_down(self):
        for needle in ("read_only: true", "no-new-privileges:true", "cap_drop:", "- ALL", "pids_limit:", "mem_limit:"):
            self.assertIn(needle, AWS_COMPOSE)
        self.assertNotIn("privileged", AWS_COMPOSE)
        self.assertNotIn("docker.sock", AWS_COMPOSE)
        self.assertNotRegex(AWS_COMPOSE, r"network_mode:\s*host")

    def test_an_init_process_passes_on_signals_and_reaps_the_reader_programs(self):
        self.assertRegex(AWS_COMPOSE, r"(?m)^\s+init: true$")

    def test_no_aws_keys_anywhere_it_uses_the_role(self):
        self.assertNotRegex(AWS_COMPOSE, r"AWS_(ACCESS_KEY_ID|SECRET_ACCESS_KEY|SESSION_TOKEN)\s*[:=]")
        self.assertIn("SMPLDOC_MAIL_SOURCE: s3", AWS_COMPOSE)

    def test_a_stop_leaves_time_to_finish_the_current_step(self):
        self.assertRegex(AWS_COMPOSE, r"(?m)^\s+stop_grace_period: 60s$")

    def test_the_port_is_loopback_only(self):
        for port in re.findall(r"(?m)^\s*-\s*\"?([^\s\"]*\d+:\d+)\"?\s*$", AWS_COMPOSE):
            self.assertTrue(port.startswith("127.0.0.1:"), port)

    def test_logs_cannot_fill_the_disk(self):
        self.assertRegex(AWS_COMPOSE, r'max-size: "\d+m"')
        self.assertRegex(AWS_COMPOSE, r'max-file: "\d+"')


if __name__ == "__main__":
    unittest.main()
