"""An OpenRouter on loopback for tests: keeps every request and answers as told."""
import json

from tests.fake_hook import FakeHook


def form(**fields):
    """A model's answer: (value, line) per field, None for one that is not there."""
    return json.dumps({n: {"found": v is not None, "value": v[0] if v else "", "line": v[1] if v else ""} for n, v in fields.items()})


def says(text, **more):
    return 200, json.dumps({"model": "maker/model-1", "choices": [{"message": {"role": "assistant", "content": text}}], **more}).encode()


class FakeOpenRouter(FakeHook):
    def __init__(self, *answers):
        super().__init__(answers)
        self.url = self.url.removesuffix("/hook")

    @property
    def bodies(self):
        return [json.loads(c["body"]) for c in self.calls]
