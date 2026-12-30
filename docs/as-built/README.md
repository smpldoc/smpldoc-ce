# As built

What each feature of the container is, as it is built: what it does, the facts and limits in the code, and the tests that
are expected to prove it. One entry for each feature in [`smpldoc/features.json`](../../smpldoc/features.json), which also
says which files belong to it. For how to use a feature, follow the link in its entry.

| Page | Features |
| --- | --- |
| [Collecting](collecting.md) | `mail-in-relay`, `relay-link`, `collect-now`, `mail-in-s3`, `mail-in-memory` |
| [Reading](reading.md) | `extract-plain-text`, `extract-pdf-image`, `document-types`, `card`, `bundle-format`, `bundle-write`, `bundle-store`, `module-openrouter` |
| [Jobs](jobs.md) | `runner`, `rules`, `workflows`, `job-moves`, `cli-admin` |
| [Sending](sending.md) | `mail-out`, `forward-targets`, `webhook`, `plugins`, `module-s3` |
| [Portal](portal.md) | `portal`, `portal-accounts`, `folders`, `ask-ai` |
| [Storage](storage.md) | `journal`, `journaled-store`, `store-sqlite`, `blob-fs`, `blob-s3`, `storage-copy`, `feature-level`, `aws-signing`, `aws-credentials` |
| [Operations](operations.md) | `log-lanes`, `component-health`, `sample-check`, `metrics`, `load`, `work-ahead`, `self-healing`, `preflight`, `canary`, `support-report` |
| [Container](container.md) | `entrypoint`, `config`, `health`, `exposure-check`, `feature-versions`, `container`, `deploy-self-host`, `deploy-kubernetes`, `deploy-aws` |

## How to read an entry

- **The number** after the name is the feature's own version ([CONTRIBUTING.md](../../CONTRIBUTING.md#features-and-versions)).
- **Since** is the first release that had it.
- **Expected tests** name a test file, the test classes in it, and what must be true for them to pass.

Run one feature's tests with `python -B -m unittest tests.test_rules`, or all of them as in
[CONTRIBUTING.md](../../CONTRIBUTING.md#checks).

## Kept in step

`tests/test_as_built.py` (`AsBuiltTest`) fails the build when a feature has no entry, an entry is at another version than
the code, a named test does not exist, a feature has no unit test, or a test file is named nowhere. So a change to a
feature raises its version, and the version leads back to its entry here.

## Tests of the project itself

These belong to no single feature.

| Test | What must be true |
| --- | --- |
| `tests/test_domain_boundary.py` | `smpldoc/domain/` imports only the standard library and itself |
| `tests/test_ci_pins.py` | CI tests on the Python the image ships, and no workflow logs in to a registry with a stored secret |
| `tests/test_release_gates.py` | The image is scanned, listed and run end to end on every pull request, and scanned again weekly |
| `tests/test_release_workflow.py` | A release is built once, tested, signed and promoted by digest, from a commit on `main` |
| `tests/test_doc_claims.py` | A tool the docs say CI runs is in a workflow, and a page named in a deploy file exists |
| `tests/test_as_built.py` | These pages match the register and the tests |
| `scripts/upgrade_test.py` | Data written by each of the last three releases is upgraded, used, rolled back and used again |
| `scripts/image_smoke.py` | The built image, locked down as in the example, reads mail and serves the portal from start to finish |
