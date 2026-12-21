"""The s3 module's put action (docs/modules/s3.md, Put): write the files the container gives it to a bucket, or
test the setup. The keys are built by the container from the operator's path template (domain/plugins.py
plan_upload); this file writes only keys under the template's fixed start, so a mistake upstream cannot write
elsewhere. Writes, never deletes. Runs in the plugin child process only."""
from smpldoc.adapters.s3_objects import check_key
from smpldoc.domain.plugins import decode_bytes, template_parts
from smpldoc.modules.s3 import KNOWN, client, explain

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
    bucket = client(s, max_bytes)
    for item in items:
        bucket.put(item["key"], decode_bytes(item["data"]))
    return {"written": len(items)}


def test(s, args, max_bytes):
    start = fixed_start(s["path"])
    for _ in client(s, max_bytes).entries(start):
        break  # one listing call proves the bucket, the keys and the address
    return {"reachable": start}
