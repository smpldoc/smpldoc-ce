"""Commands for tags, folders and the notice when something is held (docs/TYPES.md, docs/FOLDERS.md), and `reindex`. The
portal does the same with the same checks (domain/entries.py)."""
import json

from smpldoc.cli_admin import clean
from smpldoc.domain import entries, word_file
from smpldoc.domain.doctype import TYPES
from smpldoc.domain.levels import FeatureLevelTooLow

LEVEL = 4
COMMANDS = {"types", "tag-add", "tag-delete", "folders", "folder-add", "folder-delete", "notify-held", "correct"}
HOW = ("tags, folders and notices need feature level 4. Back up the data folder, then run `feature-level raise` "
       "(docs/UPGRADES.md)")
USAGE = {
    "types": "types COMPANY",
    "tag-add": "tag-add COMPANY NAME [type=TYPE] marker=WORDS [marker=WORDS ...]   (every marker is printed on the document)",
    "tag-delete": "tag-delete COMPANY NAME",
    "folders": "folders COMPANY",
    "folder-add": "folder-add COMPANY NAME [title=TEXT] [senders=A,B] [types=A,B] [people=A,B] [forward=TARGET]",
    "folder-delete": "folder-delete COMPANY NAME   (its documents stay, outside any folder)",
    "notify-held": "notify-held COMPANY TARGET|off",
    "correct": "correct COMPANY JOB_ID NAME=VALUE [NAME=VALUE ...]   (an empty value removes it)",
}


def _settings(items, many, single):
    out = {}
    for item in items:
        key, eq, value = item.partition("=")
        if not eq or key not in many and key not in single:
            raise ValueError(f"a setting is one of {', '.join(k + '=' for k in (*single, *many))}, not {clean(item, 40)!r}")
        if key in many:
            out.setdefault(key, []).extend(v.strip() for v in value.split(",") if v.strip())
        else:
            out[key] = value
    return out


def run_desk(command, args, store, out, err) -> int:
    def fail(message):
        print(message, file=err)
        return 1

    if not args:
        return fail("usage: " + USAGE[command])
    company, rest = store.find_company_by_slug(args[0]), args[1:]
    if company is None:
        return fail(f"no company {clean(args[0], 63)!r}")
    try:
        done = _run(command, company.id, rest, store, lambda text: print(text, file=out))
    except FeatureLevelTooLow:
        return fail(HOW)
    except ValueError as e:
        return fail(str(e))
    return 0 if done else fail("usage: " + USAGE[command])


def _run(command, cid, rest, store, say) -> bool:
    if command == "types" and not rest:
        for name, what in TYPES.items():
            say(f"{name:<10} {what}")
        for t in store.list_entries(cid, "tag"):
            say(f"tag {t.name}" + (f" ({t.settings['type']})" if t.settings["type"] else "") + ": " + "; ".join(clean(m, 80) for m in t.settings["markers"]))
        return True
    if command == "folders" and not rest:
        for f in store.list_entries(cid, "folder"):
            say(f"{f.name}  {clean(f.settings['title'], 80)}  {json.dumps({k: v for k, v in f.settings.items() if v and k != 'title'})}")
        return True
    if command == "tag-add" and len(rest) >= 2:
        given = {"type": "", "markers": []}
        for item in rest[1:]:  # a marker may hold a comma, so each is its own setting
            key, eq, value = item.partition("=")
            if not eq or key not in ("type", "marker"):
                return False
            if key == "marker":
                given["markers"].append(value)
            else:
                given["type"] = value
        store.put_entry(cid, "tag", rest[0], given)
        say(f"tag {rest[0]} saved: documents read from now on are checked for it")
        return True
    if command == "folder-add" and rest:
        s = _settings(rest[1:], ("senders", "types", "people"), ("title", "forward"))
        if s.get("forward") and store.get_target(cid, s["forward"]) is None:
            raise ValueError(f"no forward target named {clean(s['forward'], 41)!r}: add it with target-add first")
        store.put_entry(cid, "folder", rest[0], s)
        say(f"folder {rest[0]} saved")
        return True
    if command in ("tag-delete", "folder-delete") and len(rest) == 1:
        if not store.delete_entry(cid, command.partition("-")[0], rest[0]):
            raise ValueError("there is no such " + command.partition("-")[0])
        say("deleted")
        return True
    if command == "notify-held" and len(rest) == 1:
        if rest[0] == "off":
            store.delete_entry(cid, "notice", entries.HELD)
        elif store.get_target(cid, rest[0]) is None:
            raise ValueError(f"no forward target named {clean(rest[0], 41)!r}: add it with target-add first")
        else:
            store.put_entry(cid, "notice", entries.HELD, {"target": rest[0]})
        say("saved")
        return True
    if command == "correct" and len(rest) >= 2 and all("=" in x for x in rest[1:]):
        if not store.correct_values(cid, rest[0], dict(x.split("=", 1) for x in rest[1:])):
            raise ValueError("no such job, or it is being read or sent right now")
        say("corrected")
        return True
    return False


def reindex(store, blob, bundles, index, out) -> int:
    """Make the search index again from the bundles, and from the files themselves where there is no bundle."""
    done = 0
    index.repair()
    for company in store.list_companies():
        for job in store.list_jobs(company.id):
            docs = store.list_documents(company.id, job.id)
            for d in [d for d in docs if d.kind != "body"] or docs:
                index.put(company.id, job.id, d.id, d.filename, _text(company, d, blob, bundles))
                done += 1
    print(f"indexed {done} documents", file=out)
    return 0


def _text(company, doc, blob, bundles) -> str:
    try:
        pages = json.loads(bundles.get(company.slug, doc.id)["text.json"])["pages"]
        return "\n".join(" ".join(w["text"] for w in p["words"]) for p in pages)
    except KeyError:
        pass
    try:
        data = blob.get(company.id, doc.blob_key)
    except KeyError:
        return ""
    return data.decode("utf-8", "replace") if doc.content_type.startswith("text/plain") else word_file.text(data)
