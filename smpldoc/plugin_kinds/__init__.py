"""Plugin kinds (docs/PLUGINS.md): the code behind each kind in smpldoc/domain/plugins.py KINDS.

This package runs only in a short-lived child process the manager starts for one call (smpldoc/plugin_host.py):
it reads one request as JSON on stdin and writes one answer as JSON on stdout. A kind and an action are looked
up in a fixed table, so a request can never name other code. A crash, a hang or a memory blow-up here ends
this process only; the container carries on."""
import json
import sys

from smpldoc.domain.plugins import KINDS

MAX_REQUEST = 40_000_000  # an upload of up to 25 MB, base64 encoded, and its keys


def _module(kind):
    if kind == "s3-watch":
        from smpldoc.plugin_kinds import s3_watch
        return s3_watch
    if kind == "s3-put":
        from smpldoc.plugin_kinds import s3_put
        return s3_put
    return None


def answer(request) -> dict:
    kind, action = request.get("kind"), request.get("action")
    module = _module(kind) if kind in KINDS else None
    if module is None or action not in KINDS[kind].actions:
        return {"ok": False, "error": "Refused", "reason": "no such plugin kind or action"}
    try:
        result = getattr(module, action)(request["settings"], request.get("args") or {}, int(request["max_bytes"]))
    except module.KNOWN as e:  # each kind lists the errors whose message is safe to show
        return {"ok": False, **module.explain(e)}
    except Exception as e:  # anything else: its class only, never its message (it may hold data)
        return {"ok": False, "error": type(e).__name__, "reason": ""}
    return {"ok": True, "result": result}


def serve():
    request = json.loads(sys.stdin.buffer.read(MAX_REQUEST))
    sys.stdout.write(json.dumps(answer(request)))
    sys.stdout.flush()
