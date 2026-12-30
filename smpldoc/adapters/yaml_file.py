"""Read a workflow file (docs/WORKFLOWS.md): YAML into a plain tree that knows its lines.

The reader is `ruamel.yaml`, the one Python package in the image (requirements.txt), used only to split the text into
its parts. Nothing in a file is ever built, run or converted: every value stays the text that is written, so `on`, `no` and
`1.10` mean what they look like. Links between parts (`&a`, `*a`), types (`!x`) and more than one document are refused."""
from smpldoc.domain.flows import MAX_FILE, Node


# What the reader marks an untyped part as. Anything else was asked for with "!".
PLAIN = {"tag:yaml.org,2002:" + t for t in ("str", "int", "float", "bool", "null", "timestamp", "seq", "map")}


class YamlProblem(ValueError):
    """The file cannot be read. The message says why and is safe to show."""

    def __init__(self, what, line=0):
        super().__init__(f"line {line}: {what}" if line else what)
        self.what, self.line = what, line


def read(text: str) -> Node:
    from ruamel.yaml import YAML, YAMLError
    from ruamel.yaml.nodes import MappingNode, ScalarNode, SequenceNode
    if len(text) > MAX_FILE:
        raise YamlProblem(f"a workflow file has at most {MAX_FILE} characters")
    if "\x00" in text:
        raise YamlProblem("this is not a text file")

    def turn(node):
        line = node.start_mark.line + 1
        if id(node) in seen or node.anchor:
            raise YamlProblem("links between parts (& and *) are not used here: write the value out", line)
        seen.add(id(node))
        if str(node.tag or "") not in PLAIN:
            raise YamlProblem("types (!) are not used here", line)
        if isinstance(node, ScalarNode):
            return Node("text", str(node.value).strip(), line)
        if isinstance(node, SequenceNode):
            return Node("list", [turn(n) for n in node.value], line)
        if isinstance(node, MappingNode):
            out = {}
            for key, value in node.value:
                at = key.start_mark.line + 1
                if not isinstance(key, ScalarNode):
                    raise YamlProblem("a name on the left of : is plain text", at)
                if key.value in out:
                    raise YamlProblem(f"{key.value[:40]!r} is there twice", at)
                out[str(key.value)] = turn(value)
            return Node("map", out, line)
        raise YamlProblem("this part cannot be read", line)

    seen = set()
    try:
        root = YAML(typ="safe", pure=True).compose(text)
    except YAMLError as e:
        mark = getattr(e, "problem_mark", None) or getattr(e, "context_mark", None)
        said = " ".join(str(getattr(e, "problem", None) or "this is not YAML").split())[:120]
        raise YamlProblem(said, mark.line + 1 if mark else 0) from None
    except RecursionError:
        raise YamlProblem("too many parts inside each other") from None
    if root is None:
        raise YamlProblem("the file is empty")
    return turn(root)
