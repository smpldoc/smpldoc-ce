"""Feature versions: every file of the app belongs to one feature, and a change to a feature's files gives
that feature a new version (fix: patch, new behaviour: minor, a change an older version cannot handle:
major), so a release says exactly which parts changed.

    python scripts/check_features.py                    # the registry and who owns each file
    python scripts/check_features.py --base origin/main # also: every changed feature has a higher version

The registry is smpldoc/features.json: each feature's version, status, one-line description and files.
A version is MAJOR.MINOR.PATCH: a fix raises PATCH, new behaviour raises MINOR, and a change an older
version cannot handle (stored data it cannot read, a setting removed or renamed, a changed shape of what
is sent out) raises MAJOR. With `--advisory` the check reports and never fails (for dependency updates,
which cannot edit the registry).

Standard library only. Exit code 1 lists every problem, 2 is bad usage.
"""
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REGISTRY = "smpldoc/features.json"
OWNED = ("smpldoc", "Dockerfile", "compose.yaml", "deploy")  # what ships in, or runs, the container
SKIP = {"__pycache__"}
ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
STATUSES = ("planned", "building", "built")
KEYS = {"version", "status", "description", "paths"}


class GitError(Exception):
    pass


def run_git(*args):
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise GitError(done.stderr.strip())
    return done.stdout


def semver(text):
    return tuple(int(n) for n in text.split("."))


def check_registry(reg):
    features = reg.get("features") if isinstance(reg, dict) else None
    if not isinstance(features, dict) or not features:
        return [f"{REGISTRY}: needs a non-empty \"features\" object"]
    problems = []
    for name, f in features.items():
        if not ID.match(name):
            problems.append(f"{name}: an id is lowercase letters, digits and dashes")
        if not isinstance(f, dict):
            problems.append(f"{name}: must be an object")
            continue
        if set(f) - KEYS:
            problems.append(f"{name}: unknown keys {', '.join(sorted(set(f) - KEYS))}")
        if not SEMVER.match(str(f.get("version", ""))):
            problems.append(f"{name}: version must be MAJOR.MINOR.PATCH")
        if f.get("status") not in STATUSES:
            problems.append(f"{name}: status must be one of {', '.join(STATUSES)}")
        description = f.get("description")
        if not isinstance(description, str) or not description.strip() or "\n" in description:
            problems.append(f"{name}: description must be one line of text")
        paths = f.get("paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p for p in paths):
            problems.append(f"{name}: paths must be a non-empty list of file patterns")
    return problems


def _owners_of(reg, path):
    return [name for name, f in reg["features"].items() if any(fnmatch.fnmatchcase(path, p) for p in f["paths"])]


def owners(reg, files):
    """Each file's one owner, and a problem for each file with none or several, and each unused pattern."""
    result, problems = {}, []
    for path in sorted(files):
        names = _owners_of(reg, path)
        if not names:
            problems.append(f"{path} belongs to no feature: add it to one in {REGISTRY}")
        elif len(names) > 1:
            problems.append(f"{path} belongs to more than one feature: {', '.join(names)}")
        else:
            result[path] = names[0]
    for name, f in reg["features"].items():
        for pattern in f["paths"]:
            if not any(fnmatch.fnmatchcase(path, pattern) for path in files):
                problems.append(f"{name}: {pattern} matches no file")
    return result, problems


def bumps(base, head, changed):
    """(feature, old version, new version, files changed) for each changed feature, and the problems."""
    touched = {}
    for path in changed:
        if not path.startswith(OWNED) or path == REGISTRY:  # raising versions is bookkeeping, not a change
            continue
        names = _owners_of(head, path) or (_owners_of(base, path) if base else [])
        for name in names:
            touched.setdefault(name, []).append(path)
    old = {k: f["version"] for k, f in (base or {}).get("features", {}).items()}
    rows, problems = [], []
    for name, f in head["features"].items():
        if name in old and semver(f["version"]) < semver(old[name]):
            problems.append(f"{name}: version went down from {old[name]} to {f['version']}")
    for name in sorted(touched):
        if name not in head["features"]:
            continue  # the feature was removed
        new, was = head["features"][name]["version"], old.get(name, "")
        rows.append((name, was, new, len(touched[name])))
        if was and semver(new) <= semver(was):
            major, minor, patch = semver(was)
            problems.append(f"{name}: {touched[name][0]} changed, so its version must go up from {was}"
                            f" (a fix: {major}.{minor}.{patch + 1}, new behaviour: {major}.{minor + 1}.0,"
                            f" a change an older version cannot handle: {major + 1}.0.0)")
    return rows, problems


def app_files(root):
    found = []
    for top in OWNED:
        path = root / top
        if path.is_file():
            found.append(top)
        elif path.is_dir():
            for dirpath, dirnames, filenames in os.walk(path):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP)
                for name in sorted(filenames):
                    found.append(Path(dirpath, name).relative_to(root).as_posix())
    return found


def main(argv, root, git=run_git, say=print, env=os.environ):
    args, base_ref, advisory = list(argv), None, False
    if "--advisory" in args:
        args.remove("--advisory")
        advisory = True
    if args[:1] == ["--base"] and len(args) == 2:
        base_ref = args[1]
    elif args:
        say("usage: check_features.py [--base GIT_REF] [--advisory]")
        return 2
    try:
        head = json.loads((root / REGISTRY).read_text())
    except (OSError, ValueError) as e:
        say(f"{REGISTRY}: cannot be read: {e}")
        return 1
    problems = check_registry(head)
    if problems:
        say("\n".join(problems))
        return 1
    _, problems = owners(head, app_files(root))
    rows = []
    if base_ref:
        try:
            base = json.loads(git("show", f"{base_ref}:{REGISTRY}"))
        except (GitError, ValueError):
            base = None  # the registry is new
        changed = [p for p in git("diff", "--name-only", base_ref, "HEAD").splitlines() if p]
        rows, more = bumps(base, head, changed)
        problems += more
        summary = env.get("GITHUB_STEP_SUMMARY")
        if summary and rows:
            with open(summary, "a", encoding="utf-8") as f:
                f.write("### Features changed\n\n| Feature | Was | Now | Files |\n|---|---|---|---|\n")
                f.writelines(f"| {name} | {was or 'new'} | {new} | {count} |\n" for name, was, new, count in rows)
        for name, was, new, count in rows:
            say(f"{name}: {was or 'new'} -> {new} ({count} file{'s' if count != 1 else ''})")
    for problem in problems:
        say(problem)
    if problems and not advisory:
        return 1
    if not problems:
        say(f"features ok: {len(head['features'])} features")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], Path(__file__).resolve().parent.parent))
