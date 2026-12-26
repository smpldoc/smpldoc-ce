"""The one way text gets into a portal page: escaped."""
import html


def e(value) -> str:
    return html.escape(str(value), quote=True)
