"""Repository hygiene checks that keep this project safe to trust.

Standard library only, so it runs anywhere:
    python scripts/check_repo.py
Exit code 1 lists every problem found. These rules exist so that anyone can see
the project is not pulling in floating code, leaking secrets or running
untrusted input in CI.
"""
import re
import sys
from pathlib import Path

REQUIRED_FILES = (
    "LICENSE", "README.md", "SECURITY.md", "CHANGELOG.md", "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md", ".github/dependabot.yml", ".github/CODEOWNERS",
)

USES = re.compile(r"^\s*-?\s*uses:\s*(\S+)", re.MULTILINE)
FULL_SHA = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
DOCKER_DIGEST = re.compile(r"^docker://[^@\s]+@sha256:[0-9a-f]{64}$")
TOP_LEVEL_PERMISSIONS = re.compile(r"^permissions:", re.MULTILINE)
PULL_REQUEST_TARGET = re.compile(r"^\s*pull_request_target\b", re.MULTILINE)
PIPE_TO_SHELL = re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z)?sh\b")
FROM = re.compile(r"^\s*FROM\s+(?:--\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE | re.MULTILINE)
# Shapes of real credentials from common providers. A prefix alone (a variable name, a doc that says "the
# sk_live_ key") never matches: each shape needs the secret part after it.
LEAK_SHAPES = {
    "AWS access key id": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "private key block": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}"),
    "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    "Slack webhook": re.compile(r"hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]{16,}"),
    "Stripe or Clerk secret key": re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    "webhook signing secret": re.compile(r"\bwhsec_[A-Za-z0-9+/=]{20,}"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    "npm token": re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"),
    "PyPI token": re.compile(r"\bpypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,}"),
    "GitLab token": re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"),
    "Docker Hub token": re.compile(r"\bdckr_pat_[A-Za-z0-9_-]{27,}"),
    "Anthropic key": re.compile(r"\bsk-ant-[a-z]+\d{2}-[A-Za-z0-9_-]{32,}"),
    "OpenAI key": re.compile(r"\bsk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{32,}"),
    "SendGrid key": re.compile(r"\bSG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}\b"),
}
# Every address in the repository is a reserved example or a no-reply address (RFC 2606 and 6761).
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
SAFE_EMAIL_DOMAINS = ("example.com", "example.org", "example.net", "users.noreply.github.com", "github.com")
SAFE_EMAIL_TLDS = ("test", "example", "invalid", "localhost")
# Links to private chats or tool sessions mean nothing to a reader and may expose a private workspace.
NOTES = {
    "private chat or session link": re.compile(r"claude\.ai/(?:code/session|chat)|chatgpt\.com/(?:c|share)/"),
    "tool session trailer": re.compile(r"^Claude-Session:", re.MULTILINE),
}
SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", ".data", "htmlcov"}
# CI tools are installed from a requirements file with exact versions and hashes, never by name alone.
EXACT_REQUIREMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9.+!-]+$")
PIP_INSTALL = re.compile(r"\bpip3?\s+install\b[^\n]*")


def check_pins(text: str, filename: str) -> list[str]:
    errors = []
    for ref in USES.findall(text):
        if ref.startswith("./"):
            continue
        ok = DOCKER_DIGEST.match(ref) if ref.startswith("docker://") else FULL_SHA.match(ref)
        if not ok:
            errors.append(f"{filename}: {ref} is not pinned to a full commit SHA or image digest")
    return errors


def check_permissions(text: str, filename: str) -> list[str]:
    if TOP_LEVEL_PERMISSIONS.search(text):
        return []
    return [f"{filename}: missing top-level permissions (default to read-only)"]


def check_triggers(text: str, filename: str) -> list[str]:
    if PULL_REQUEST_TARGET.search(text):
        return [f"{filename}: pull_request_target runs untrusted code with secrets; do not use it"]
    return []


def check_pipe_to_shell(text: str, filename: str) -> list[str]:
    return [f"{filename}: downloads and runs a script in one step; download, verify, then run"
            for _ in PIPE_TO_SHELL.findall(text)]


def check_leaks(text: str, filename: str) -> list[str]:
    return [f"{filename}: looks like a {label}" for label, shape in LEAK_SHAPES.items() if shape.search(text)]


def check_emails(text: str, filename: str) -> list[str]:
    errors = []
    for domain in sorted({d.lower() for d in EMAIL.findall(text)}):
        if domain.rsplit(".", 1)[-1] in SAFE_EMAIL_TLDS:
            continue
        if any(domain == d or domain.endswith("." + d) for d in SAFE_EMAIL_DOMAINS):
            continue
        errors.append(f"{filename}: has an address at {domain}; use example.com or a .test address")
    return errors


def check_notes(text: str, filename: str) -> list[str]:
    return [f"{filename}: has a {label}" for label, shape in NOTES.items() if shape.search(text)]


def check_requirements(text: str, filename: str) -> list[str]:
    errors = []
    for line in text.replace("\\\n", " ").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        name, *options = line.split()
        if not EXACT_REQUIREMENT.match(name):
            errors.append(f"{filename}: {name} is not pinned to an exact version (name==version)")
        if not any(o.startswith("--hash=sha256:") for o in options):
            errors.append(f"{filename}: {name} has no --hash; install with --require-hashes")
    return errors


def check_pip_installs(text: str, filename: str) -> list[str]:
    return [f"{filename}: `{m.group(0).strip()}` installs without --require-hashes"
            for m in PIP_INSTALL.finditer(text) if "--require-hashes" not in m.group(0)]


def check_dockerfile(text: str, filename: str) -> list[str]:
    errors, stages = [], set()
    for image, stage in FROM.findall(text):
        if image != "scratch" and image not in stages and "@sha256:" not in image:
            errors.append(f"{filename}: base image {image} is not pinned by digest")
        if stage:
            stages.add(stage)
    return errors


def check_required_files(root: Path) -> list[str]:
    return [f"missing required file {name}" for name in REQUIRED_FILES if not (root / name).is_file()]


def tracked_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*")
                  if p.is_file() and not (set(p.relative_to(root).parts) & SKIP_DIRS))


def run(root: Path) -> list[str]:
    errors = check_required_files(root)
    for path in tracked_files(root):
        name = str(path.relative_to(root))
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary files cannot hold the text shapes we look for
        errors += check_leaks(text, name) + check_emails(text, name) + check_notes(text, name)
        if path.parent == root / ".github" / "workflows" and path.suffix in {".yml", ".yaml"}:
            for check in (check_pins, check_permissions, check_triggers, check_pipe_to_shell, check_pip_installs):
                errors += check(text, name)
        if path.name.startswith("requirements") and path.suffix == ".txt":
            errors += check_requirements(text, name)
        if path.name == "Dockerfile" or path.name.startswith("Dockerfile."):
            errors += check_dockerfile(text, name)
    return errors


if __name__ == "__main__":
    problems = run(Path(__file__).resolve().parent.parent)
    for problem in problems:
        print(f"::error::{problem}")
    sys.exit(1 if problems else 0)
