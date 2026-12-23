"""The openrouter module's compare action (docs/modules/openrouter.md, Compare): have the AI read a document that was read
well, so the two can be compared. Which jobs, and the comparison, are the container's work (smpldoc/second_reader.py); this
file makes the call. Runs in the plugin child process only."""
from smpldoc.modules.openrouter import KNOWN, ask, explain, test

__all__ = ("KNOWN", "ask", "explain", "test")
