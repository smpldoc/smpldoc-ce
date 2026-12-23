"""One call to OpenRouter's chat API with pictures and a strict form (docs/modules/openrouter.md). Runs only in the plugin
child process. TLS is verified, a redirect is never followed (the key and the pages would go somewhere nobody named), the
answer is capped, and an error says what happened in our words, never in the service's."""
import base64
import http.client
import json
import urllib.error
import urllib.request

ADDRESS = "https://openrouter.ai"
MAX_ANSWER = 2_000_000
PRIVACY = {"zero-retention": {"zdr": True, "data_collection": "deny"}, "no-training": {"data_collection": "deny"}, "any": {}}


class AiError(Exception):
    """A call that brought no answer. The class name is logged; the message is safe to show."""


class AiKeyRefused(AiError):
    pass


class AiNoCredit(AiError):
    pass


class AiNoModel(AiError):
    pass


class AiBusy(AiError):
    pass


class AiDown(AiError):
    pass


class AiRefused(AiError):
    pass


def _by_status(status):
    if status == 401:
        return AiKeyRefused("the API key was refused (401)")
    if status == 402:
        return AiNoCredit("the account has no credit left for this model (402)")
    if status == 404:
        return AiNoModel("no company runs this model with your privacy setting, images and structured outputs (404)")
    if status in (408, 425, 429):
        return AiBusy(f"the model is busy or its limit is reached ({status})")
    if status >= 500:
        return AiDown(f"the service answered {status}")
    return AiRefused(f"the service refused the request ({status})")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request_body(model, privacy, question, schema, pictures) -> dict:
    """What is sent: the question, the pictures, the form as a strict JSON schema, and who may run the model."""
    content = [{"type": "text", "text": "The document, page by page:"}]
    content += [{"type": "image_url", "image_url": {"url": f"data:{kind};base64,{data}"}} for kind, data in pictures]
    return {"model": model, "messages": [{"role": "system", "content": question}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "form", "strict": True, "schema": schema}},
            "provider": {"require_parameters": True, **PRIVACY[privacy]},
            "temperature": 0, "max_tokens": 2000 + 200 * len(schema["properties"]), "stream": False}


def ask(body, key, address=ADDRESS, timeout=50) -> dict:
    """{"text": the model's answer, "model": the one that gave it}. Raises AiError."""
    req = urllib.request.Request(address.rstrip("/") + "/api/v1/chat/completions", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "smpldoc-ce"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_ANSWER + 1)
    except urllib.error.HTTPError as e:
        e.close()
        raise _by_status(e.code) from None
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        raise AiDown(f"the service could not be reached: {type(e).__name__}") from None
    if len(raw) > MAX_ANSWER:
        raise AiRefused("the answer is too large")
    try:
        doc = json.loads(raw)
        if isinstance(doc.get("error"), dict):  # an error after the service had already said 200
            code = doc["error"].get("code")
            raise _by_status(code if isinstance(code, int) else 500)
        choice = doc["choices"][0]
        text = choice["message"].get("content")
    except (ValueError, RecursionError, KeyError, IndexError, TypeError, AttributeError):
        raise AiRefused("the service's answer could not be read") from None
    if isinstance(choice.get("error"), dict):
        raise AiDown("the model stopped on an error")
    return {"text": text if isinstance(text, str) else "", "model": str(doc.get("model") or "")[:120]}


def picture(kind: str, data: bytes) -> tuple:
    return kind, base64.b64encode(data).decode("ascii")
