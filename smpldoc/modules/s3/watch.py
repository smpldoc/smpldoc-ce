"""The s3 module's watch action (docs/modules/s3.md, Watch): list a bucket folder, fetch one file, or test the
setup. Read only: it never writes, moves or deletes anything in the bucket. Runs in the plugin child process only."""
from smpldoc.adapters.s3_inbox import S3Error
from smpldoc.adapters.s3_objects import check_key
from smpldoc.domain.plugins import encode_bytes, wanted
from smpldoc.modules.s3 import KNOWN, client, explain

MAX_LISTING = 25_000_000  # bytes of one page of the listing; max_bytes is the limit for a file, not for this
MAX_LISTED = 10_000  # keys read from the folder per call; a longer folder is listed in parts
__all__ = ("KNOWN", "explain", "list", "fetch", "test")


def list(s, args, max_bytes):  # noqa: A001 - the call's name
    """The wanted files, in the order of their names, after the key in `after`. `next` is where the part after this one
    starts, when it is not the last."""
    files, last, complete = [], args.get("after") or "", True
    for n, (key, size, etag) in enumerate(client(s, max(max_bytes, MAX_LISTING)).entries(s["folder"], start_after=last or None)):
        if n >= MAX_LISTED:
            complete = False
            break
        last = key
        try:
            check_key(key)
        except ValueError:
            continue  # a key smpldoc could not fetch safely is left alone
        if wanted(key, s["folder"], s["match"]):
            files.append({"key": key, "size": size, "etag": etag})
    return {"files": files, "complete": complete, "next": last}


def fetch(s, args, max_bytes):
    key = args["key"]
    if not wanted(key, s["folder"], s["match"]):
        raise ValueError("not a file this plugin watches")
    data = client(s, max_bytes).get(key)
    if data is None:
        raise S3Error("the file is gone from the bucket")
    return {"data": encode_bytes(data)}


def test(s, args, max_bytes):
    """Lists the folder, then reads the smallest file in it: being allowed to list is not being allowed to read."""
    listed = list(s, {}, max_bytes)
    small = min((f for f in listed["files"] if f["size"] <= max_bytes), key=lambda f: f["size"], default=None)
    if small is not None:
        fetch(s, {"key": small["key"]}, max_bytes)
    return {"files": len(listed["files"]), "complete": listed["complete"], "read": small is not None}
