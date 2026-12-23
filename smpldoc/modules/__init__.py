"""Modules (docs/modules/): the code behind each action of each module in smpldoc/domain/plugins.py MODULES.

This package runs only in a short-lived child process the manager starts for one call (smpldoc/plugin_host.py):
it reads one request as JSON on stdin and writes one answer as JSON on stdout. A module, an action and a call
are looked up in fixed tables, so a request can never name other code. A crash, a hang or a memory blow-up here
ends this process only; the container carries on.

Each action is its own file, smpldoc/modules/<module>/<action>.py, which imports only its module's shared part
(smpldoc/modules/<module>/__init__.py), never another action."""
import importlib
import json
import sys

from smpldoc.domain.plugins import MODULES


def _action(module, action):
    if module not in MODULES or action not in MODULES[module].actions:
        return None
    return importlib.import_module(f"smpldoc.modules.{module}.{action}")  # names from the fixed tables only


def answer(request) -> dict:
    module, action, call = request.get("kind"), request.get("action"), request.get("call")
    code = _action(module, action) if isinstance(module, str) and isinstance(action, str) else None
    if code is None or call not in MODULES[module].actions[action].calls:
        return {"ok": False, "error": "Refused", "reason": "no such module, action or call"}
    try:
        result = getattr(code, call)(request["settings"], request.get("args") or {}, int(request["max_bytes"]))
    except code.KNOWN as e:  # each module lists the errors whose message is safe to show
        return {"ok": False, **code.explain(e)}
    except Exception as e:  # anything else: its class only, never its message (it may hold data)
        return {"ok": False, "error": type(e).__name__, "reason": ""}
    return {"ok": True, "result": result}


def serve(max_request):
    """max_request: the most bytes read, set by the manager from SMPLDOC_MAX_MESSAGE_BYTES (plugin_host.limits)."""
    request = json.loads(sys.stdin.buffer.read(max_request))
    sys.stdout.write(json.dumps(answer(request)))
    sys.stdout.flush()
