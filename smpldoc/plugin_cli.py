"""Plugin commands (docs/PLUGINS.md, docs/modules/). The same checks as the container: a setup that would be refused at run
time is refused here, with the reason."""
import sys

from smpldoc.cli_admin import clean
from smpldoc.domain.levels import FeatureLevelTooLow
from smpldoc.domain.plugins import (MODULES, PluginError, action_settings, actions_on, export, parse_import, parse_settings,
                                    vet_plugin)
from smpldoc.plugin_host import PluginHost, read_states

COMMANDS = {"plugin-kinds", "plugins", "plugin-add", "plugin-test", "plugin-delete", "plugin-import", "plugin-export"}
LEVEL = ("plugins need feature level 2. Back up the data folder, then run `feature-level raise` (docs/UPGRADES.md); "
         "from then on, versions before plugins no longer start on this data folder")
USAGE = {
    "plugins": "plugins COMPANY",
    "plugin-add": "plugin-add COMPANY NAME KIND actions=ACTION,... setting=value ...   (each kind's actions and settings: plugin-kinds)",
    "plugin-test": "plugin-test COMPANY NAME",
    "plugin-delete": "plugin-delete COMPANY NAME",
    "plugin-import": "plugin-import COMPANY FILE   (FILE: a JSON file as plugin-export writes, or - to read it from stdin)",
    "plugin-export": "plugin-export COMPANY",
}


def _setting_lines(name, p, when):
    if "enum" in p:
        return f"  {name}: {' | '.join(p['enum'])} ({when}). {p.get('description', '')}"
    return f"  {name} ({when}): {p.get('type', '')}. {p.get('description', '')}"


def kinds_text():
    lines = []
    for m in MODULES.values():
        lines.append(f"{m.name}  {m.label}")
        lines.append(f"  actions (required): one or more of {', '.join(m.actions)}, as actions={','.join(m.actions)}")
        for name, p in m.properties.items():
            when = "required" if name in m.required else f"default {m.defaults[name]!r}" if name in m.defaults else "optional"
            lines.append(_setting_lines(name, p, when))
        for a in m.actions.values():
            lines.append(f"  action {a.name} ({a.direction}): {a.label}")
            for name, p in a.properties.items():
                when = f"default {a.defaults[name]!r}" if name in a.defaults else "optional"
                lines.append("  " + _setting_lines(f"{a.name}.{name}", p, when))
    return "\n".join(lines)


def _summary(p, action):
    s = action_settings(p.settings, action)
    if action == "watch":
        return f"s3://{clean(s['bucket'], 63)}/{clean(s['folder'], 500)}" + (f" match {clean(s['match'])}" if s["match"] else "")
    if action == "put":
        return (f"s3://{clean(s['bucket'], 63)}/{clean(s['path'], 300)}" + (f" files {clean(s['files'])}" if s["files"] else "")
                + (" with values.json" if s["values"] == "json" else ""))
    if action in ("read", "compare"):
        return f"{clean(s['model'], 120)} " + (s["when"] if action == "read" else s["how-often"]) + f" {s['privacy']}"
    return ""


def run_plugins(command, args, open_store, data_dir, env, out, err, stdin=None) -> int:
    def say(msg):
        print(msg, file=out)

    def fail(msg):
        print(msg, file=err)
        return 1

    if command == "plugin-kinds":
        say(kinds_text())
        return 0
    if not args:
        return fail(f"usage: {USAGE[command]}")
    store = open_store()
    try:
        company = store.find_company_by_slug(args[0])
        if company is None:
            return fail(f"no company {clean(args[0], 63)!r}")
        cid, rest = company.id, args[1:]

        if command == "plugins":
            states = read_states(data_dir)
            for p in store.list_plugins(cid):
                try:
                    p = type(p)(p.company_id, p.name, p.kind, vet_plugin(p.name, p.kind, p.settings))
                except PluginError as e:
                    say(f"{p.name}  {clean(p.kind, 40)}  refused: {e}")
                    continue
                st = states.get(f"{cid}/{p.name}")
                if st:  # refused for something only the running container sees, such as where a key file leads
                    say(f"{p.name}  {p.kind}  {st['state']} since {st['since']} ({st['code']}): run plugin-test for the reason")
                    continue
                say(f"{p.name}  {p.kind}")
                for action in actions_on(p):
                    st = states.get(f"{cid}/{p.name}/{action}")
                    shown = (f"{st['state']} since {st['since']}" + (f" ({st['code']})" if st.get("code") else "")
                             + (f", {clean(st['note'])}" if st.get("note") else "")) if st else "not run yet"
                    say(f"  {action}  {shown}  {_summary(p, action)}")
            return 0

        if command == "plugin-export":
            say(export(store.list_plugins(cid)))
            return 0

        if command == "plugin-add":
            if len(rest) < 2:
                return fail(f"usage: {USAGE[command]}")
            try:
                store.add_plugin(cid, rest[0], rest[1], parse_settings(rest[2:]))
            except FeatureLevelTooLow as e:
                return fail(LEVEL if store.feature_level() < 2 else str(e))
            except (PluginError, ValueError) as e:
                return fail(str(e))
            say(f"plugin {rest[0]} added. Check it now with: plugin-test {args[0]} {rest[0]}")
            return 0

        if command == "plugin-import":
            if len(rest) != 1:
                return fail(f"usage: {USAGE[command]}")
            try:
                if rest[0] == "-":
                    text = (stdin or sys.stdin).read(300_000)
                else:
                    with open(rest[0], encoding="utf-8") as f:
                        text = f.read(300_000)
            except OSError as e:
                return fail(f"cannot read {clean(rest[0])}: {e.strerror}")
            try:
                plugins = parse_import(text)
            except PluginError as e:
                return fail(f"nothing added: {e}")
            taken = [name for name, _k, _s in plugins if store.get_plugin(cid, name)]
            if taken:
                return fail(f"nothing added: a plugin named {taken[0]!r} already exists (plugin-delete it first)")
            try:
                for name, kind, settings in plugins:
                    store.add_plugin(cid, name, kind, settings)
            except FeatureLevelTooLow as e:
                return fail(LEVEL if store.feature_level() < 2 else str(e))
            except (PluginError, ValueError) as e:
                return fail(str(e))
            say(f"{len(plugins)} plugin{'' if len(plugins) == 1 else 's'} added")
            return 0

        if len(rest) != 1:
            return fail(f"usage: {USAGE[command]}")
        plugin = store.get_plugin(cid, rest[0])
        if plugin is None:
            return fail(f"no plugin {clean(rest[0], 41)!r}")
        if command == "plugin-delete":
            store.delete_plugin(cid, plugin.name)
            say(f"plugin {plugin.name} deleted (rules that use it see no more files from it)")
            return 0
        # plugin-test
        ok, why = PluginHost(store, data_dir, env=env).test(plugin)
        if not ok:
            return fail(f"failed: {clean(why, 300)}")
        say(f"ok: {clean(why, 300)}")
        return 0
    finally:
        store.close()
