# 0001: Patch releases by default before 1.0

- Status: accepted
- Date: 2026-12-06

## Context

Before 1.0, semantic versioning puts no rules on what goes into a minor or a patch release. If every
feature bumps the minor number, the number tells users nothing and 1.0 looks closer than it is.

## Decision

- **Every release is a patch by default:** 0.1.1, 0.1.2 and so on. That covers fixes, small features,
  docs and dependency updates.
- **A minor release (0.x.0) is a deliberate choice** by a maintainer, with the reason in the release
  notes. It is right when a release:
  - changes the bundle format or the relay protocol in a way an older reader cannot handle,
  - removes or renames a setting,
  - changes stored data so that an older release will not start on it, or
  - adds a set of features big enough to announce.
- **1.0 promises** that the bundle format, the relay protocol and the configuration stay stable.
- **Batch changes.** Merged work collects under `[Unreleased]` in `CHANGELOG.md`. Merging a pull
  request does not start a release. Security fixes go out the same day.
- **The release workflow enforces it.** It accepts only the next patch after the latest tag. The next
  minor or major needs the **Minor or major release** box ticked. Skipped numbers are refused.

## Consequences

- Version numbers grow slowly, and a minor bump tells users to read the notes.
- A tag pushed by hand gets the same checks, so it cannot skip them.

## Revisit when

- The project reaches 1.0. After that, semantic versioning's own rules apply.
