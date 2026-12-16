"""The s3-watch kind (docs/PLUGINS.md): list a bucket folder, fetch one file, or test the setup. Read only:
it never writes, moves or deletes anything in the bucket. Runs in the plugin child process only."""
import os

from smpldoc.adapters.aws_creds import CredentialError, CredentialProvider
from smpldoc.adapters.s3_inbox import S3Error
from smpldoc.adapters.s3_objects import S3Objects, check_key
from smpldoc.domain.plugins import encode_bytes, wanted

MAX_LISTED = 10_000  # keys read from the folder per poll; past this the listing is reported as not complete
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


def _client(s, max_bytes):
    if s["credentials"] == "files":
        creds = CredentialProvider({"AWS_ACCESS_KEY_ID": _read(s["key-id-file"]), "AWS_SECRET_ACCESS_KEY": _read(s["secret-file"])})
    else:
        creds = CredentialProvider(os.environ)  # the container's role, or AWS_* the operator set
    return S3Objects(s["bucket"], s["region"], creds, endpoint=s.get("endpoint") or None, timeout=20, max_bytes=max_bytes)


def list(s, args, max_bytes):  # noqa: A001 - the action's name
    files, complete = [], True
    for n, (key, size, etag) in enumerate(_client(s, max_bytes).entries(s["folder"])):
        if n >= MAX_LISTED:
            complete = False
            break
        try:
            check_key(key)
        except ValueError:
            continue  # a key smpldoc could not fetch safely is left alone
        if wanted(key, s["folder"], s["match"]):
            files.append({"key": key, "size": size, "etag": etag})
    return {"files": files, "complete": complete}


def fetch(s, args, max_bytes):
    key = args["key"]
    if not wanted(key, s["folder"], s["match"]):
        raise ValueError("not a file this plugin watches")
    data = _client(s, max_bytes).get(key)
    if data is None:
        raise S3Error("the file is gone from the bucket")
    return {"data": encode_bytes(data)}


def test(s, args, max_bytes):
    listed = list(s, args, max_bytes)
    return {"files": len(listed["files"]), "complete": listed["complete"]}
