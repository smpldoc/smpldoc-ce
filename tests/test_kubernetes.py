"""Static hardening checks for the Kubernetes example (deploy/kubernetes). CI also applies it to a throwaway
cluster under the `restricted` Pod Security Standard and checks it there (the `kubernetes` job in deploy.yml)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KUBE = ROOT / "deploy" / "kubernetes"
MANIFEST = (KUBE / "smpldoc.yaml").read_text()
KUSTOMIZATION = (KUBE / "kustomization.yaml").read_text()
COMPOSE = (ROOT / "compose.yaml").read_text()


def kinds(text):
    return re.findall(r"(?m)^kind: (\w+)$", text)


class KubernetesExampleTest(unittest.TestCase):
    def test_the_namespace_enforces_the_restricted_pod_security_standard(self):
        self.assertIn("Namespace", kinds(MANIFEST))
        self.assertIn("pod-security.kubernetes.io/enforce: restricted", MANIFEST)

    def test_the_container_is_locked_down(self):
        for line in ("runAsNonRoot: true", "runAsUser: 10001", "runAsGroup: 10001", "fsGroup: 10001",
                     "readOnlyRootFilesystem: true", "allowPrivilegeEscalation: false", "type: RuntimeDefault"):
            self.assertIn(line, MANIFEST)
        self.assertRegex(MANIFEST, r"capabilities:\n\s+drop:\n\s+- ALL")
        self.assertNotRegex(MANIFEST, r"privileged: true|hostNetwork: true|hostPID: true|hostPath:")

    def test_the_pod_holds_no_kubernetes_api_token(self):
        self.assertIn("ServiceAccount", kinds(MANIFEST))
        self.assertEqual(MANIFEST.count("automountServiceAccountToken: false"), 2)  # account and pod

    def test_kubernetes_adds_no_smpldoc_settings_of_its_own(self):
        # A Service named smpldoc makes Kubernetes add SMPLDOC_SERVICE_HOST, SMPLDOC_PORT=tcp://... and more to the
        # pod. The app refuses unknown SMPLDOC_* settings, and SMPLDOC_PORT would be wrong, so turn that off.
        self.assertIn("enableServiceLinks: false", MANIFEST)

    def test_memory_and_scratch_space_are_limited(self):
        self.assertRegex(MANIFEST, r"limits:\n(\s+\S+: \S+\n)*\s+memory: 512Mi")
        self.assertRegex(MANIFEST, r"emptyDir:\n\s+medium: Memory\n\s+sizeLimit: 16Mi")

    def test_one_writer_at_a_time(self):
        # One journal and one SQLite view on one volume: never two pods at once, even during an upgrade.
        self.assertIn("replicas: 1", MANIFEST)
        self.assertRegex(MANIFEST, r"strategy:\n\s+type: Recreate")
        self.assertIn("ReadWriteOnce", MANIFEST)

    def test_reader_programs_are_reaped_and_a_stop_leaves_time_to_finish(self):
        # Kubernetes has no `init: true`; a shared process namespace makes the pod's pause process reap them.
        self.assertIn("shareProcessNamespace: true", MANIFEST)
        self.assertIn("terminationGracePeriodSeconds: 60", MANIFEST)

    def test_health_probes_use_the_quiet_endpoints(self):
        self.assertRegex(MANIFEST, r"livenessProbe:\n\s+httpGet:\n\s+path: /healthz")
        # Not /readyz: it turns 503 while the relay is unreachable, and a relay outage must not take the portal
        # out of the Service. Alert on /readyz or /metrics instead (docs/OPERATIONS.md).
        self.assertRegex(MANIFEST, r"readinessProbe:\n\s+httpGet:\n\s+path: /healthz")
        self.assertNotIn("path: /readyz", MANIFEST)

    def test_nothing_is_exposed_outside_the_cluster(self):
        self.assertNotIn("Ingress", [k for k in kinds(MANIFEST) if k != "NetworkPolicy"])
        self.assertNotRegex(MANIFEST, r"LoadBalancer|NodePort|externalIPs")
        self.assertIn("type: ClusterIP", MANIFEST)

    def test_network_policy_allows_no_inbound_and_only_dns_and_https_out(self):
        self.assertIn("NetworkPolicy", kinds(MANIFEST))
        self.assertRegex(MANIFEST, r"policyTypes:\n\s+- Ingress\n\s+- Egress")
        self.assertRegex(MANIFEST, r"port: 53")
        self.assertRegex(MANIFEST, r"port: 443")
        self.assertNotRegex(MANIFEST, r"(?m)^\s+ingress:\n\s+- ")

    def test_no_secret_is_written_in_the_example(self):
        self.assertNotRegex(MANIFEST + KUSTOMIZATION, r"SMPLDOC_RELAY_TOKEN\s*[:=]\s*\S")
        self.assertNotIn("kind: Secret", MANIFEST)

    def test_linking_happens_once_and_never_replaces_a_working_token(self):
        # Linking again cuts off the old token, so the init step links only when nothing is set up yet.
        self.assertIn("initContainers:", MANIFEST)
        self.assertIn("test -s /data/relay_token", MANIFEST)
        self.assertIn("exec python -m smpldoc link", MANIFEST)

    def test_it_runs_the_same_signed_release_as_compose(self):
        compose_digest = re.search(r"image: \S+@(sha256:[0-9a-f]{64})", COMPOSE).group(1)
        self.assertIn("image: ghcr.io/smpldoc/smpldoc-ce\n", MANIFEST)
        self.assertIn(f"digest: {compose_digest}", KUSTOMIZATION)

    def test_the_relay_address_is_set_in_one_place(self):
        self.assertIn("SMPLDOC_RELAY_URL=", KUSTOMIZATION)
        self.assertIn("SMPLDOC_PORTAL=local", KUSTOMIZATION)


if __name__ == "__main__":
    unittest.main()
