# 0004: Upgrades are a checked restart, never a live code swap

- Status: accepted
- Date: 2026-12-14

## Context

People run smpldoc-ce on their own machines and in their own cloud accounts, and nobody from the
project can see when an upgrade goes wrong there. An upgrade must not lose mail, must not fail
silently, and must be easy to undo. People asked for upgrades that do not take the service down, as
some operating system updates install without a restart.

What the design already gives us: mail waits at the relay (or in the inbox bucket) and is confirmed
only after it is in the journal; jobs resume after a stop; the SQLite view is rebuilt from the
journal; and `run.lock` allows one writer per data folder. So a short stop of the engine costs
nothing but a delay.

## Options

- **a. Safe restart.** Every code change is a restart of the signed image: check it, drain the old
  container, start the new one, watch it. Add the scaffolding that makes this safe: a read-only
  preflight on the operator's data, event versions with a feature level the operator raises, an
  upgrade test against data from earlier releases on every pull request, logs split into engine, UI
  and lifecycle lanes with error codes, and health reported per part.
- **b. a, plus live data packs.** Rules and card patterns ship as signed data applied without a
  restart and recorded in the journal.
- **c. a and b, plus a standby container.** A second container waits, caught up, and takes over
  through a lease in the bucket.
- **Patching code in a running process** (for example reloading Python modules) was ruled out: running
  threads keep old functions and objects keep old classes, which is the silent failure we want to
  avoid, and code outside the signed image would run.

## Decision

**a.** The engine pauses for seconds during an upgrade; nothing is lost and nothing new has to run.

## Consequences

- Upgrades are documented in [UPGRADES.md](../UPGRADES.md), with the steps that work today and the
  parts being built, in this order: log lanes and error codes; health per part; event versions and the
  feature level; `preflight`; the upgrade test in `_auto:deploy`; `report` and a canary.
- Until the feature level exists, a release that adds a journal event type says so in its notes,
  because an older version will not start on a journal that holds it.
- The example compose files give the container 60 seconds to stop, so a long reading step finishes
  before the switch.
- The container still never updates itself and makes no new outbound call. A notice of a new release
  comes from the operator's own tools (release notifications, a dependency bot in their own repo).
- b and c can be proposed later in their own issues if the pause or the pace of rule changes becomes
  a real problem.
