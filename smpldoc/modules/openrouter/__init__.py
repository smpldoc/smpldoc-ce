"""The openrouter module's shared part (docs/modules/openrouter.md): ask a model to fill in a form from pictures. Both of
the module's actions ask the same way; they differ in when the container asks and what it does with the answer. Runs in
the plugin child process only, with the settings of one action (domain/plugins.py action_settings)."""
import re

from smpldoc.adapters.openrouter import ADDRESS, AiError, AiKeyRefused, request_body
from smpldoc.adapters.openrouter import ask as call
from smpldoc.domain.answer_form import instructions, schema

KNOWN = (AiError, OSError)
KEY = re.compile(r"[\x21-\x7e]{8,300}")
# A white picture, 32 by 32: what `test` sends, so nothing of yours leaves the container.
BLANK = ("iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAAAAABWESUoAAAAFklEQVR42mP4TwAwjCoYVTCqYKQqAAA/aPwuqUTQyAAAAABJRU5ErkJggg==")


def explain(e) -> dict:
    if isinstance(e, OSError):  # only the key file is opened here
        return {"error": "AiKeyRefused", "reason": "the key file could not be read"}
    return {"error": type(e).__name__, "reason": str(e)[:200]}


def _key(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        key = f.read(500).strip()
    if not KEY.fullmatch(key):
        raise AiKeyRefused("the key file does not hold an API key")
    return key


def ask(s, args, max_bytes):
    """args: question, fields [[name, type]], pictures [[content type, base64]]."""
    body = request_body(s["model"], s["privacy"], args["question"], schema([tuple(f) for f in args["fields"]]), args["pictures"])
    return call(body, _key(s["key-file"]), s.get("endpoint") or ADDRESS)


def test(s, args, max_bytes):
    """One real call with a blank page: the key, the model, the privacy setting, pictures and the form all have to work."""
    fields = [("title", "text")]
    got = ask(s, {"question": instructions(fields), "fields": fields, "pictures": [["image/png", BLANK]]}, max_bytes)
    return {**got, "fields": fields}
