# 0008: One pinned package, to read workflow files

- Status: accepted
- Date: 2026-12-27

## Context

A workflow ([WORKFLOWS.md](../WORKFLOWS.md)) is a file people read, write and keep in Git, as they do for GitHub Actions and Azure
Pipelines. Those are YAML. Python's standard library has no YAML reader, and until now the image held no Python package.

## Options

- **a. JSON or TOML.** Nothing to add. JSON has no comments, and a list of steps is hard to read in both.
- **b. A small reader of our own for part of YAML.** Nothing to add, but files that every other tool accepts would be refused, and a parser for
  untrusted text is ours to keep safe.
- **c. One well-known package.**

## Decision

**c**, `ruamel.yaml`. It is pure Python in one wheel for every platform, so nothing is compiled, and it reads YAML 1.2, where `on` and `no` are
words. It is pinned to one version by hash (`requirements.txt`), installed only while the image is built, and listed in the SBOM.

It only splits the text into parts (`smpldoc/adapters/yaml_file.py`). It never builds an object, and links, types and files over 20,000
characters are refused. Only an admin can save a file. The package is loaded when a file is read, not when the container starts.

## Consequences

- `smpldoc/domain/` still imports only the standard library.
- A second package needs a decision of its own.
