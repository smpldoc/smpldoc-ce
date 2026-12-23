"""The openrouter module's read action (docs/modules/openrouter.md, Read): a second reader for a document the built-in
one could not read. When to ask, and checking the answer, are the container's work (smpldoc/second_reader.py); this file
makes the call. Runs in the plugin child process only."""
from smpldoc.modules.openrouter import KNOWN, ask, explain, test

__all__ = ("KNOWN", "ask", "explain", "test")
