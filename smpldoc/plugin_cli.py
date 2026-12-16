"""Plugin commands (docs/PLUGINS.md). The same checks as the container: a setup that would be refused at run
time is refused here, with the reason."""
import sys

from smpldoc.cli_admin import clean
from smpldoc.domain.levels import FeatureLevelTooLow
from smpldoc.domain.plugins import KINDS, PluginError, export, parse_import, parse_settings, validate_plugin
from smpldoc.plugin_host import PluginHost, read_states

COMMANDS = {"plugin-kinds", "plugins", "plugin-add", "plugin-test", "plugin-delete", "plugin-import", "plugin-export"}
LEVEL = ("plugins need feature level 2. Back up the data folder, then run `feature-level raise` (docs/UPGRADES.md); "
         "from then on, versions before plugins no longer start on this data folder")
USAGE = {
    "plugins": "plugins COMPANY",
    "plugin-add": "plugin-add COMPANY NAME KIND setting=value ...   (settings of each kind: plugin-kinds)",
    "plugin-test": "plugin-test COMPANY NAME",
    "plugin-delete": "plugin-delete COMPANY NAME",
    "plugin-import": "plugin-import COMPANY FILE   (FILE: a JSON file as plugin-export writes, or - to read it from stdin)",
    "plugin-export": "plugin-export COMPANY",
}


def kinds_text():
    lines = []
    for k in KINDS.values():
        lines.append(f"{k.name}  ({k.direction})  {k.label}")
        props, required = k.schema["properties"], set(k.schema.get("required", ()))
        for name, p in props.items():
            choice = " | ".join(p["enum"]) if "enum" in p else p.get("type", "")
            when = "required" if name in required else f"default {k.defaults[name]!r}" if name in k.defaults else "optional"
            lines.append(f"  {name} ({when}): {choice}. {p.get('description', '')}" if "enum" not in p
                         else f"  {name}: {choice} ({when}). {p.get('description', '')}")
    return "\n".join(lines)


def _summary(p):
    s = p.settings
    if p.kind == "s3-watch":
        return f"s3://{clean(s['bucket'], 63)}/{clean(s['folder'], 500)}" + (f" match {clean(s['match'])}" if s["match"] else "")
    if p.kind == "s3-put":
        return (f"s3://{clean(s['bucket'], 63)}/{clean(s['path'], 300)}" + (f" files {clean(s['files'])}" if s["files"] else "")
                + (" with values.json" if s["values"] == "json" else ""))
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
                st = states.get(f"{cid}/{p.name}")
                try:
                    validate_plugin(p.name, p.kind, p.settings)
                    shown = (f"{st['state']} since {st['since']}" + (f" ({st['code']})" if st.get("code") else "")) if st else "not run yet"
                except PluginError as e:
                    shown = f"refused: {e}"
                say(f"{p.name}  {p.kind}  {shown}  {_summary(p)}")
            return 0

        if command == "plugin-export":
            say(export(store.list_plugins(cid)))
            return 0

        if command == "plugin-add":
            if len(rest) < 2:
                return fail(f"usage: {USAGE[command]}")
            try:
                store.add_plugin(cid, rest[0], rest[1], parse_settings(rest[2:]))
            except FeatureLevelTooLow:
                return fail(LEVEL)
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
            except FeatureLevelTooLow:
                return fail(LEVEL)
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
