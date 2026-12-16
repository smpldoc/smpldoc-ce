"""The s3-put kind (docs/PLUGINS.md): write the files the container gives it to a bucket, or test the setup.
The keys are built by the container from the operator's path template (domain/plugins.py plan_upload); this
module writes only keys under the template's fixed start, so a mistake upstream cannot write elsewhere.
Runs in the plugin child process only."""
from smpldoc.adapters.aws_creds import CredentialError
from smpldoc.adapters.s3_inbox import S3Error
from smpldoc.adapters.s3_objects import check_key
from smpldoc.domain.plugins import decode_bytes, template_parts
from smpldoc.plugin_kinds.s3_watch import _client, explain  # the same bucket client, keys and errors

KNOWN = (S3Error, CredentialError, OSError)
__all__ = ("KNOWN", "explain", "put", "test")


def fixed_start(path):
    """The folder every key of this template starts with: the text before the first placeholder, up to its last '/'."""
    first = template_parts(path)[0]
    text = first[1] if first[0] == "text" else ""
    return text[:text.rfind("/") + 1]


def put(s, args, max_bytes):
    start, items = fixed_start(s["path"]), args["items"]
    for item in items:
        if not check_key(item["key"]).startswith(start):
            raise ValueError("a key outside the plugin's path")
    client = _client(s, max_bytes)
    for item in items:
        client.put(item["key"], decode_bytes(item["data"]))
    return {"written": len(items)}


def test(s, args, max_bytes):
    start = fixed_start(s["path"])
    for _ in _client(s, max_bytes).entries(start):
        break  # one listing call proves the bucket, the keys and the address
    return {"reachable": start}
