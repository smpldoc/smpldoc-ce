"""Build the image in CI, whichever registry answers. The base image is pinned by digest, so Amazon ECR Public and Docker
Hub can only hand over the same bytes. Each is asked in turn, with no login; when both refuse, wait and ask again.

    python -B scripts/build_image.py smpldoc-ce:ci

Only fetching the base is tried again. A build that fails is a failed build."""
import re
import subprocess
import sys
import time
from pathlib import Path

ECR, HUB = "public.ecr.aws/docker/library/", "docker.io/library/"
WAITS = (0, 15, 45, 120)  # seconds before each round
BASE = re.compile(r"^FROM (" + re.escape(ECR) + r"\S+@sha256:[0-9a-f]{64})", re.MULTILINE)


def fetch_base(ref, run, sleep):
    """The registry that handed the base over, or None."""
    for wait in WAITS:
        sleep(wait)
        for registry in (ECR, HUB):
            if run(["docker", "pull", "--quiet", ref.replace(ECR, registry, 1)]) == 0:
                return registry
            print(f"{registry} did not hand over the base image", file=sys.stderr)
    return None


def build(tag, dockerfile, run, sleep=time.sleep):
    bases = BASE.findall(dockerfile)
    if len(bases) != 1:
        print(f"expected one base image from {ECR} with a digest, found {len(bases)}", file=sys.stderr)
        return 2
    registry = fetch_base(bases[0], run, sleep)
    if registry is None:
        return 1
    return run(["docker", "build", "-t", tag, "-f", "-", "."], dockerfile.replace(ECR + bases[0][len(ECR):], registry + bases[0][len(ECR):]))


def _run(command, text=None):
    return subprocess.run(command, input=text, text=True).returncode


if __name__ == "__main__":
    sys.exit(build(sys.argv[1], Path("Dockerfile").read_text(encoding="utf-8"), _run))
