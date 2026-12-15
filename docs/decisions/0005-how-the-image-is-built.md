# 0005: How the image is built, and the numbers we watch

- Status: accepted
- Date: 2026-12-15

## Context

The image is the product. It has to stay small, patched, easy to check and easy to change one part at a
time. We compared it with current guidance for container images (pinned minimal bases, an SBOM on every
build, signed provenance) and with how n8n builds its image.

n8n is a useful comparison: a self-hosted workflow tool with many integrations in one image. Its build
([docker/images](https://github.com/n8n-io/n8n/tree/master/docker/images)) has these parts:

- a separate base image (`n8n-base`) built by its own workflow and pinned by digest. A new base reaches
  the app only when the pin changes;
- a hardened Alpine base with no blanket `apk upgrade`: patched packages come from moving the pin;
- multi-stage builds, so compilers exist only in the stage that builds native modules;
- layers ordered from least to most often changed, so an app change rebuilds only the last layers;
- `tini` as the first process, and a pinned Dockerfile syntax version.

## What we do, and what changes

| Practice | smpldoc-ce | Change |
|---|---|---|
| Base pinned by digest, updated by reviewed pull requests | Yes (Dependabot, waits a week) | None |
| Nothing to build at run time | Yes: standard library only, `pip` removed. No compiler, so no second stage needed | None |
| Stable layers first, the app last | Yes: OS packages, then `COPY smpldoc/` | None |
| Non-root, read-only root, no capabilities, no new privileges | Yes, and CI starts it that way and proves it | None |
| Health check | Yes (`/healthz`) | None |
| Scan gate on every pull request | Yes: fixable high and critical fail the build | None |
| SBOM on every build, signed provenance on releases | Yes: SBOM kept with every CI run; releases are signed with cosign, with provenance and an SBOM attached | None |
| Two architectures | Yes: amd64 and arm64 | None |
| Risky parsing in a separate, limited process | Yes: the PDF and image reader and the rules run as time- and memory-limited programs (n8n does the same for code in workflows) | None |
| An init process first | No | **Added:** `init: true` in both compose files and `--init` in CI. It passes stop signals on and cleans up the reader programs |
| Numbers watched over time | No | **Added:** every pull request's run summary shows image size, layers, packages, known vulnerabilities by severity and the seconds it takes to become healthy (`scripts/image_numbers.py`) |
| Each part versioned on its own | No | **Added** in [decision 0004](0004-features-versioned-on-their-own.md) |

## Numbers, and what each one tells you

| Number | Why it matters | Where |
|---|---|---|
| Image size | Pull time and disk; it grows with every package | Run summary |
| Layers | Many small layers slow pulls; one huge layer rebuilds on every change | Run summary |
| Packages (SBOM) | Each package is something to patch | Run summary, SBOM artifact |
| Known vulnerabilities, by severity and with a fix | The scan gate stops fixable high and critical ones; the rest are tracked | Run summary, scan step |
| Seconds to healthy | Start time after a deploy or restart | Run summary |
| Busy share and time per step | Whether one container is still enough ([SCALING.md](../SCALING.md)) | `/metrics`, `load` |

## Open choices

**Base image.** a) Keep `python:slim` on Debian and apply Debian's fixes at build time (recommended now:
Poppler and Tesseract come signed from Debian). b) A hardened Python image, as n8n uses for Node. Fewer
packages, but we would need to check its licence and that Poppler and Tesseract are available. c) Build our own
minimal base in a separate workflow, as n8n does. More to run. Revisit if the base's own vulnerabilities
dominate the numbers.

**Applying OS fixes at build time.** n8n does not upgrade packages during the build, so the same pin always
gives the same bytes. We do upgrade, because the upstream image can lag Debian's security fixes and our scan
gate would otherwise block pull requests. The SBOM records every version either way.

**Turning numbers into gates.** a) Report only (now). b) Fail a pull request that goes over a size or
package budget, set from about five runs of real numbers. c) Fail on any growth that has no note in the pull
request. Choose b once the numbers have settled.

**Not adopted for now:** a pinned Dockerfile syntax version (one more image to pull and keep updated), and
a Dockerfile linter (`tests/test_container.py` and `scripts/check_repo.py` already check the rules we rely on).

## Consequences

- Both compose files change, so the deploy features have new versions.
- Each pull request shows the image numbers next to the coverage report, so growth is seen when it happens.
