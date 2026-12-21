"""The s3 module's shared part (docs/modules/s3.md): the bucket client, its keys and the errors safe to show.
Every action of the module uses it; a change here is a change to every action. Runs in the plugin child process
only, with the settings of one action (domain/plugins.py action_settings)."""
import os

from smpldoc.adapters.aws_creds import CredentialError, CredentialProvider
from smpldoc.adapters.s3_inbox import S3Error
from smpldoc.adapters.s3_objects import S3Objects

KNOWN = (S3Error, CredentialError, OSError)


def explain(e) -> dict:
    if isinstance(e, S3Error) and "larger than the allowed size" in str(e):
        return {"error": "TooLarge", "reason": "the file is larger than SMPLDOC_MAX_MESSAGE_BYTES"}
    if isinstance(e, OSError):  # only the key files are opened here
        return {"error": "CredentialError", "reason": "a key file could not be read"}
    return {"error": type(e).__name__, "reason": str(e)[:200]}


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read(500).strip()


def client(s, max_bytes):
    if s["credentials"] == "files":
        creds = CredentialProvider({"AWS_ACCESS_KEY_ID": _read(s["key-id-file"]), "AWS_SECRET_ACCESS_KEY": _read(s["secret-file"])})
    else:
        creds = CredentialProvider(os.environ)  # the container's role, or AWS_* the operator set
    return S3Objects(s["bucket"], s["region"], creds, endpoint=s.get("endpoint") or None, timeout=20, max_bytes=max_bytes)
