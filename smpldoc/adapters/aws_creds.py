"""Where the container gets AWS credentials. Prefer a platform role over long-lived keys:
1. AWS_ACCESS_KEY_ID + AWS_SECRET_ACCESS_KEY (+ AWS_SESSION_TOKEN): for local trials.
2. AWS_SHARED_CREDENTIALS_FILE: a file in the AWS credentials format (profile AWS_PROFILE, default
   `default`), mounted as a Docker or Kubernetes secret. For S3-compatible servers (Cloudflare R2, MinIO)
   and AWS from outside AWS. Static keys only: a profile that would run a command, assume a role or
   sign in is refused, and the default ~/.aws folder is never read unless it is named.
3. An ECS task role (AWS_CONTAINER_CREDENTIALS_RELATIVE_URI), read from the fixed ECS address.
4. An EC2 instance role through IMDSv2 (a token first, never the older unauthenticated call).
The two metadata addresses are fixed link-local constants, never taken from settings, redirects are
not followed, and nothing here is ever logged. No error quotes a credential or a line of the file."""
import configparser
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

REFRESH_BEFORE = timedelta(minutes=5)
ECS_PATH = re.compile(r"^/[A-Za-z0-9._~/-]*$")
MAX_FILE_BYTES = 64 * 1024
FILE_KEYS = {"aws_access_key_id", "aws_secret_access_key", "aws_session_token"}


class CredentialError(Exception):
    pass


@dataclass(frozen=True)
class Credentials:
    access_key: str
    secret_key: str = field(repr=False)
    token: Optional[str] = field(default=None, repr=False)
    expires: Optional[datetime] = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class CredentialProvider:
    def __init__(self, env, *, ecs_base="http://169.254.170.2", imds_base="http://169.254.169.254", now=None, timeout=2):
        self.env, self.ecs_base, self.imds_base, self.timeout = env, ecs_base, imds_base, timeout
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._opener = urllib.request.build_opener(_NoRedirect)
        self._cached = None

    def get(self) -> Credentials:
        c = self._cached
        if c is None or (c.expires is not None and c.expires - self._now() < REFRESH_BEFORE):
            c = self._cached = self._load()
        return c

    # -- sources ---------------------------------------------------------------------
    def _load(self) -> Credentials:
        key, secret = self.env.get("AWS_ACCESS_KEY_ID"), self.env.get("AWS_SECRET_ACCESS_KEY")
        path = self.env.get("AWS_SHARED_CREDENTIALS_FILE")
        if path:
            if key or secret:
                raise CredentialError("set AWS_SHARED_CREDENTIALS_FILE or AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, not both")
            return self._from_file(path, self.env.get("AWS_PROFILE") or "default")
        if key or secret:
            if not (key and secret):
                raise CredentialError("set both AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, or neither")
            return Credentials(key, secret, self.env.get("AWS_SESSION_TOKEN") or None, None)
        uri = self.env.get("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
        if uri:
            if not ECS_PATH.match(uri) or uri.startswith("//") or ".." in uri.split("/"):
                raise CredentialError("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI is not a plain path")
            return self._parse(self._call("GET", self.ecs_base + uri))
        try:
            token = self._call("PUT", self.imds_base + "/latest/api/token", {"X-aws-ec2-metadata-token-ttl-seconds": "21600"}).decode()
            hdr = {"X-aws-ec2-metadata-token": token}
            role = self._call("GET", self.imds_base + "/latest/meta-data/iam/security-credentials/", hdr).decode().split()[0]
            return self._parse(self._call("GET", self.imds_base + "/latest/meta-data/iam/security-credentials/" + role, hdr))
        except (CredentialError, IndexError):
            raise CredentialError("no AWS credentials: set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, or run with an ECS task role or an EC2 instance role") from None

    @staticmethod
    def _from_file(path, profile) -> Credentials:
        def fail(why):
            return CredentialError(f"AWS_SHARED_CREDENTIALS_FILE {why}")
        try:
            with open(path, "rb") as f:
                raw = f.read(MAX_FILE_BYTES + 1)
        except OSError:
            raise fail("could not be read") from None
        if len(raw) > MAX_FILE_BYTES:
            raise fail("is larger than 64 KB")
        parser = configparser.RawConfigParser(default_section="\0none")
        try:
            parser.read_string(raw.decode("utf-8"))
        except (UnicodeDecodeError, configparser.Error):
            raise fail("is not in the AWS credentials format ([profile] then name = value lines)") from None
        if not parser.has_section(profile):
            raise fail(f"has no [{profile}] profile") if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", profile) else fail("has no such profile")
        values = dict(parser.items(profile))
        if set(values) - FILE_KEYS - {"region", "output"}:
            raise fail("may hold only aws_access_key_id, aws_secret_access_key and aws_session_token (no command, role or sign-in)")
        key, secret = values.get("aws_access_key_id", "").strip(), values.get("aws_secret_access_key", "").strip()
        if not (key and secret):
            raise fail("needs both aws_access_key_id and aws_secret_access_key in the profile")
        return Credentials(key, secret, values.get("aws_session_token", "").strip() or None, None)

    def _call(self, method, url, headers=None) -> bytes:
        req = urllib.request.Request(url, method=method, headers=headers or {}, data=b"" if method == "PUT" else None)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                return resp.read(100_000)
        except (urllib.error.URLError, OSError, TimeoutError):
            raise CredentialError("the credentials service did not answer") from None

    @staticmethod
    def _parse(body: bytes) -> Credentials:
        try:
            d = json.loads(body)
            exp = datetime.strptime(d["Expiration"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if d.get("Expiration") else None
            return Credentials(d["AccessKeyId"], d["SecretAccessKey"], d.get("Token") or None, exp)
        except (ValueError, KeyError, TypeError):
            raise CredentialError("the credentials service sent something unreadable") from None
