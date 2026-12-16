"""Static security checks for deploy/aws/storage.yaml, the bucket for SMPLDOC_STORAGE=s3. CI cannot
deploy it, so what matters is asserted on the text: a private, versioned, encrypted bucket kept when
the stack goes, TLS only, and roles that can list, read and write under the storage prefix and nothing
else: no delete, no other folder, no other bucket."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
T = (ROOT / "deploy" / "aws" / "storage.yaml").read_text()


def policy_block():
    return T[T.index("StoragePolicy:"):T.index("InstanceRole:")]


class StorageTemplateTest(unittest.TestCase):
    def test_the_bucket_is_private_encrypted_versioned_and_kept_on_stack_delete(self):
        for needle in ("BlockPublicAcls: true", "BlockPublicPolicy: true", "IgnorePublicAcls: true", "RestrictPublicBuckets: true",
                       "SSEAlgorithm: AES256", "BucketOwnerEnforced", "DeletionPolicy: Retain", "UpdateReplacePolicy: Retain"):
            self.assertIn(needle, T)
        self.assertRegex(T, r"VersioningConfiguration:\s*\n\s*Status: Enabled")

    def test_only_tls_is_accepted(self):
        self.assertRegex(T, r"aws:SecureTransport:\s*false")

    def test_a_wildcard_is_only_ever_used_to_deny(self):
        statements = re.split(r"\n\s*- Sid: ", T)[1:]
        self.assertTrue(statements)
        for st in statements:
            if re.search(r"Principal:\s*['\"]?\*|Action:\s*['\"]?(?:s3:)?\*", st):
                self.assertIn("Effect: Deny", st, st.splitlines()[0])
        self.assertNotRegex(T, r"AWS:\s*['\"]?\*")
        self.assertNotRegex(T, r"(?m)Resource:\s*['\"]?\*['\"]?\s*$")

    def test_the_policy_grants_exactly_list_read_and_write_under_the_prefix(self):
        block = policy_block()
        self.assertEqual(set(re.findall(r"s3:[A-Z][A-Za-z]+", block)), {"s3:ListBucket", "s3:GetObject", "s3:PutObject"})
        self.assertIn("s3:prefix", block)
        self.assertIn("${StoragePrefix}", block)
        for arn in re.findall(r"\$\{StorageBucket\.Arn\}/[^\"]*", block):
            self.assertTrue(arn.startswith("${StorageBucket.Arn}/${StoragePrefix}"), arn)

    def test_the_prefix_must_look_like_the_containers_own_check(self):
        block = T[T.index("  StoragePrefix:\n"):T.index("  NoncurrentVersionDays:")]
        line = next(x for x in block.splitlines() if x.strip().startswith("AllowedPattern:"))
        pattern = re.compile(line.split(":", 1)[1].strip().strip('"'))
        for ok in ("smpldoc/", "acme/smpldoc/", "a.b-c_d/"):
            self.assertTrue(pattern.match(ok), ok)
        for bad in ("", "smpldoc", "/smpldoc/", "../", "a//", "Smp ldoc/", "*/"):
            self.assertFalse(pattern.match(bad), bad)

    def test_old_versions_and_stuck_uploads_expire_so_cost_stays_bounded(self):
        self.assertIn("NoncurrentVersionExpiration", T)
        self.assertIn("AbortIncompleteMultipartUpload", T)
        self.assertNotRegex(T, r"(?m)^\s+ExpirationInDays:", "current objects must never expire: they are the journal")

    def test_both_a_vm_and_a_container_role_can_use_the_policy_and_it_can_be_attached_elsewhere(self):
        self.assertIn("ec2.amazonaws.com", T)
        self.assertIn("ecs-tasks.amazonaws.com", T)
        self.assertIn("aws:SourceAccount", T)
        for out in ("InstanceProfileName:", "TaskRoleArn:", "PolicyArn:"):
            self.assertIn(out, T[T.index("Outputs:"):])

    def test_outputs_give_the_settings_the_container_needs_and_no_key(self):
        out = T[T.index("Outputs:"):]
        for name in ("SMPLDOC_STORAGE=s3", "SMPLDOC_STORAGE_BUCKET", "SMPLDOC_STORAGE_REGION", "SMPLDOC_STORAGE_PREFIX"):
            self.assertIn(name, out)
        self.assertNotIn("AWS::IAM::AccessKey", T)
        self.assertNotIn("AWS::IAM::User", T)

    def test_it_is_documented(self):
        self.assertIn("deploy/aws/storage.yaml", (ROOT / "docs" / "DEPLOY_AWS.md").read_text())
        self.assertIn("deploy/aws/storage.yaml", (ROOT / "docs" / "IDENTITY.md").read_text())


if __name__ == "__main__":
    unittest.main()
