"""Event versions and the feature level (docs/UPGRADES.md, "Feature level").

Every journal event says which version of its shape it is ("v" in its data; none means 1). The data
folder has a feature level, which only the operator raises (`feature-level raise`). A version of an
event may be written only once the folder is at the level it needs, so a new release keeps writing
what the release before it reads, and rolling back stays safe, until the operator raises the level.

How a release adds a new event shape, without breaking the one before it:
  - a new kind of event:   VERSIONS["archive_job"] = {1: 2}  (written only at level 2 or higher)
  - a changed shape:       VERSIONS["add_target"] = {1: 1, 2: 2}, with
                           UPCAST[("add_target", 1)]   old args -> new args, to read old events
                           DOWNCAST[("add_target", 2)] new args -> old args, to write below level 2
  - and MAX_LEVEL = 2.
An image that meets an event or a level it cannot read stops (JournalTooNew, SD-STORE-105) rather
than guess. Pure functions: nothing here touches a file.
"""

# The highest feature level this version reads and can raise a data folder to.
MAX_LEVEL = 5

# Store method -> {event version: the feature level needed to write it}.
VERSIONS = {method: {1: 1} for method in (
    "add_company", "create_job", "set_status", "complete_job", "move_job", "settle_delivery", "restore_job",
    "add_event", "add_rule", "set_rule_enabled", "delete_rule", "add_target", "delete_target", "settle_send", "wait_send", "add_hook",
    "delete_hook", "set_feature_level")}
# Level 2: plugins (docs/PLUGINS.md). A version that reads only level 1 stops at start on a folder raised to 2.
# Level 3: modules (docs/modules/). Version 2 of add_plugin saves a module with its actions, `s3` with
# `actions=watch,put`. Below level 3 a setup with one action is written as the kind it had before modules
# (`s3-watch`, `s3-put`), which the versions before read; a setup with more than one action needs level 3.
VERSIONS.update({"add_plugin": {1: 2, 2: 3}, "delete_plugin": {1: 2}})
# Level 4: entries (domain/entries.py): an operator's own tags, folders, and who hears that something is held.
# Level 5: workflows (domain/flows.py), an entry the versions before would keep but never run. Version 2 of put_entry has the
# same shape; it is there so that they stop at start rather than leave a workflow's jobs lying.
VERSIONS.update({"put_entry": {1: 4, 2: 5}, "delete_entry": {1: 4}})


def _plugin_up(args):
    from .plugins import from_legacy
    kind, settings = from_legacy(args.get("kind"), args.get("settings"))
    return {**args, "kind": kind, "settings": settings}


def _plugin_down(args):
    from .plugins import to_legacy
    old = to_legacy(args.get("kind"), args.get("settings"))
    if old is None:
        raise FeatureLevelTooLow("a plugin with more than one action, or a provider other than aws, needs feature level 3. Back up the data folder, then "
                                 "run `feature-level raise` (docs/UPGRADES.md); or add one plugin per action")
    return {**args, "kind": old[0], "settings": old[1]}


def _entry_down(args):
    if args.get("kind") == "workflow":
        raise FeatureLevelTooLow("workflows need feature level 5. Back up the data folder, then run `feature-level raise` (docs/UPGRADES.md)")
    return args


UPCAST = {("add_plugin", 1): _plugin_up, ("put_entry", 1): dict}    # (method, version) -> function: args at that version -> args at version + 1
DOWNCAST = {("add_plugin", 2): _plugin_down, ("put_entry", 2): _entry_down}  # (method, version) -> function: args at that version -> args at version - 1

HOW_TO_FIX = ("Start the newer version again, or restore the backup taken before the feature level was "
              "raised (docs/UPGRADES.md).")


class JournalTooNew(RuntimeError):
    """The journal holds something a newer version wrote, which this version cannot read."""

    code = "SD-STORE-105"

    def __init__(self, seq, why):
        super().__init__(f"{self.code}: {f'event {seq} ' if seq else ''}{why}. {HOW_TO_FIX}")
        self.seq = seq


class FeatureLevelTooLow(ValueError):
    """A write that needs a higher feature level than the data folder is at."""


def check_view(level):
    """A database a newer version already brought past this version's level."""
    if level > MAX_LEVEL:
        raise JournalTooNew(None, f"this data folder is at feature level {level}; this version reads up to {MAX_LEVEL}")


def for_write(method, level, args):
    """(version, args) to write at this feature level: the newest version the level allows, with the
    args turned back into that version's shape."""
    allowed = [v for v, need in VERSIONS[method].items() if need <= level]
    if not allowed:
        raise FeatureLevelTooLow(f"{method} needs feature level {min(VERSIONS[method].values())}; "
                                 f"this data folder is at {level}")
    version, newest = max(allowed), max(VERSIONS[method])
    for v in range(newest, version, -1):
        args = DOWNCAST[(method, v)](args)
    return version, args


def for_read(seq, method, version, args, type_="an event"):
    """The args of a journal event in the newest shape this version knows. Refuses what it cannot read."""
    if method not in VERSIONS:
        raise JournalTooNew(seq, f"is {type_}, which this version does not know")
    if not isinstance(version, int) or version not in VERSIONS[method]:
        raise JournalTooNew(seq, f"is version {version} of {type_}; this version reads up to "
                                 f"{max(VERSIONS[method])}")
    if method == "set_feature_level" and args.get("level", 0) > MAX_LEVEL:
        raise JournalTooNew(seq, f"raised this data folder to feature level {args['level']}; this version "
                                 f"reads up to {MAX_LEVEL}")
    for v in range(version, max(VERSIONS[method])):
        args = UPCAST[(method, v)](args)
    return args
