"""Pull request text checks: the title, the description and every commit message stay fit for the public record.

check_repo.py reads the files. This reads what a pull request adds around them, which a squash merge copies
into main for good: the title and description from the event GitHub saves at $GITHUB_EVENT_PATH, and the
commit messages from `git log base..head` (the checkout needs the history). It fails on the same secret
shapes, private chat or session links and personal addresses as check_repo.py, and on co-author and tool
session trailers. Dependency updates write their own text, so for them it only warns.

    GITHUB_EVENT_PATH=event.json python -B scripts/check_pr_text.py

Standard library only, no network, no secret. Exit code 1 lists every problem, 2 is bad usage. A title or
description edited after the last push is read again on the next push.
"""
import json
import os
import re
import subprocess
import sys

from check_repo import LEAK_SHAPES, NOTES, check_emails, check_leaks, check_notes

__all__ = ["LEAK_SHAPES", "NOTES", "check_pull_request", "commit_messages", "main"]

# Trailers name the people or tools behind a change. The project's history describes the change only
# (CONTRIBUTING.md), and a trailer's address or session link should not be copied into main.
TRAILERS = {
    "Co-Authored-By": re.compile(r"^co-authored-by:", re.IGNORECASE | re.MULTILINE),
    "Claude-Session": re.compile(r"^claude-session:", re.IGNORECASE | re.MULTILINE),
}
DEPENDABOT = "dependabot[bot]"
FIX = ("Edit the pull request title or description to remove it, or reword the commit "
       "(git commit --amend, or git rebase -i for an older one) and push again.")


def check_text(text: str, where: str) -> list[str]:
    # check_notes also finds a Claude-Session trailer; TRAILERS reports it once, with the line to remove.
    notes = [e for e in check_notes(text, where) if not e.endswith("tool session trailer")]
    errors = check_leaks(text, where) + check_emails(text, where) + notes
    return errors + [f"{where}: has a {name}: trailer; remove the line"
                     for name, shape in TRAILERS.items() if shape.search(text)]


def check_pull_request(pr: dict, commits: list[tuple[str, str]]) -> list[str]:
    errors = check_text(pr.get("title") or "", "pull request title")
    errors += check_text(pr.get("body") or "", "pull request description")
    for sha, message in commits:
        subject = message.strip().splitlines()[0] if message.strip() else ""
        errors += check_text(message, f"commit {sha[:7]} ({subject[:60]})")
    return errors


def commit_messages(base: str, head: str, cwd: str | None = None) -> list[tuple[str, str]]:
    done = subprocess.run(["git", "log", "--format=%H%x1f%B%x1e", f"{base}..{head}"],
                          cwd=cwd, capture_output=True, text=True, check=True)
    commits = []
    for record in done.stdout.split("\x1e"):
        if "\x1f" in record:
            sha, message = record.strip("\n").split("\x1f", 1)
            commits.append((sha, message))
    return commits


def main(env=os.environ, read_commits=commit_messages) -> int:
    path = env.get("GITHUB_EVENT_PATH")
    if not path:
        print("usage: GITHUB_EVENT_PATH=<event.json> python -B scripts/check_pr_text.py")
        return 2
    with open(path, encoding="utf-8") as f:
        pr = json.load(f).get("pull_request")
    if not pr:
        print("Not a pull request: nothing to check.")
        return 0
    problems = check_pull_request(pr, read_commits(pr["base"]["sha"], pr["head"]["sha"]))
    advisory = (pr.get("user") or {}).get("login") == DEPENDABOT
    level = "warning" if advisory else "error"
    for problem in problems:
        print(f"::{level}::{problem}")
    if problems:
        print(FIX)
    else:
        print("The pull request title, description and commit messages are fit for the public record.")
    return 1 if problems and not advisory else 0


if __name__ == "__main__":
    sys.exit(main())
