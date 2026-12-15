"""The image's numbers for the CI run summary: size, layers, packages, known vulnerabilities and how long
it takes to become healthy. Report only: the scan step is the gate (docs/decisions/0005).

    python scripts/image_numbers.py --size BYTES --layers N --sbom SBOM.json --vulns TRIVY.json --start SECONDS

Standard library only. Writes a table to $GITHUB_STEP_SUMMARY when set, and always to standard output.
"""
import json
import os
import sys

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
ARGS = ("--size", "--layers", "--sbom", "--vulns", "--start")


def packages(path):
    with open(path, encoding="utf-8") as f:
        return len(json.load(f).get("components") or [])


def vulnerabilities(path):
    """({severity: count}, how many have a fixed version) from a Trivy JSON report."""
    with open(path, encoding="utf-8") as f:
        report = json.load(f)
    counts, fixable = dict.fromkeys(SEVERITIES, 0), 0
    for result in report.get("Results") or []:
        for v in result.get("Vulnerabilities") or []:
            counts[v.get("Severity") if v.get("Severity") in counts else "UNKNOWN"] += 1
            fixable += bool(v.get("FixedVersion"))
    return counts, fixable


def _or_unknown(read, path):
    try:
        return read(path)
    except (OSError, ValueError):
        return None


def table(size, layers, sbom, vulns, start):
    count = _or_unknown(packages, sbom)
    found = _or_unknown(vulnerabilities, vulns)
    if found:
        c, fixable = found
        vuln_text = (f"{c['CRITICAL']} critical, {c['HIGH']} high, {c['MEDIUM']} medium, {c['LOW']} low"
                     f" ({fixable} with a fix)")
    else:
        vuln_text = "unknown"
    rows = [("Image size", f"{size / 1_000_000:.1f} MB"), ("Layers", str(layers)),
            ("Packages (SBOM)", "unknown" if count is None else str(count)),
            ("Known vulnerabilities", vuln_text), ("Seconds to healthy", f"{start:g}")]
    return "### Image numbers\n\n| Number | Value |\n|---|---|\n" + "".join(f"| {k} | {v} |\n" for k, v in rows)


def main(argv, env=os.environ):
    values = dict(zip(argv[::2], argv[1::2], strict=False))  # an odd count fails the length check below
    if len(argv) != 2 * len(ARGS) or set(values) != set(ARGS):
        print("usage: image_numbers.py " + " ".join(f"{a} VALUE" for a in ARGS), file=sys.stderr)
        return 2
    try:
        size, layers, start = int(values["--size"]), int(values["--layers"]), float(values["--start"])
    except ValueError:
        print("--size and --layers are whole numbers, --start a number of seconds", file=sys.stderr)
        return 2
    text = table(size, layers, values["--sbom"], values["--vulns"], start)
    print(text)
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
