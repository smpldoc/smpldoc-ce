# Plugins

A plugin is a **typed setup** of something the container already knows how to do: you pick a module,
switch on the actions you want and fill in their settings. The container checks every setup, tests it
on request, runs each action apart from everything else, and tells you whether it loaded, was refused
or is broken.

Plugins work from the command line and from the portal's **Admin → Plugins** page.

| Module | Actions | Page |
|---|---|---|
| `s3`: an S3-compatible bucket (AWS S3, Cloudflare R2, MinIO, Backblaze B2, Wasabi) | **Watch**: make a job of each new file in a folder. **Put**: write a job's files to the bucket | [modules/s3.md](modules/s3.md) |
| `openrouter`: an AI model with your own key, as a second reader. Sends pages out | **Read**: fields from a document the built-in reader could not read. **Compare**: now and then, check the two against each other | [modules/openrouter.md](modules/openrouter.md) |

## What a plugin is, and is not

- **A module** ships in the image: one product, such as a bucket. It has the settings its actions share,
  each with a type, and its **actions**, each a switch with its own settings and its own small file of
  code. `plugin-kinds` lists them.
- **A plugin** is your setup of a module for one company, under a name: `scans`, `archive`. It names the
  actions switched on, `actions=watch,put`; each action's settings carry its name, `watch.folder=in/`.
- **Never code.** A setting is one of the module's settings and of its type, or the plugin is refused
  with the reason. Nothing you write runs in the container. Secrets are never a setting: a setting
  can only name a file that holds one.

## Checked before it runs

The code a plugin runs is the module's own, in the signed image. A setup cannot bring any: it is text in
named fields. Every setup passes the same check when it is added, when it is imported, and again each time
before it runs. One that does not pass is refused with the reason, and nothing of it runs.

| Checked | Refused |
|---|---|
| Its shape | Anything but a name, a module and that module's settings, each of its type and length. In an import file also a key written twice, or anything beside `name`, `kind` and `settings` |
| Its text | Hidden characters: line breaks, control characters, and characters that reorder text on a screen |
| Its patterns | Regular expressions with the shapes that can make matching explode, as for rules |
| Its address | An `endpoint` that is not `https` (plain `http` only to this machine), holds a user name or a path, or is an address that is never a bucket service, such as a cloud's metadata address |
| Its key files | A path under `/proc`, `/sys` or `/dev`, one with `..`, one of the container's own secrets, or a file that does not hold a key |

`tests/test_plugin_safety.py` runs malformed and hostile setups through this check. It also scans the module
code on every change: a short list of imports, and no call that runs text as code, starts a program or
deletes a file.

## Kept apart from everything else

| What can go wrong | What happens |
|---|---|
| A call crashes, hangs, uses too much memory or cannot be started | Each call runs in its own short-lived process, with a 60-second limit and a 256 MB memory limit (more only when you raise `SMPLDOC_MAX_MESSAGE_BYTES`). Only that call fails (`SD-PLUG-101`). A watch that is slow holds up nothing: mail and jobs carry on while it answers |
| The same action fails 3 times in a row | That action is **broken**: paused for 15 minutes, then tried once more (`SD-PLUG-102`). It resumes by itself when the call that failed works. The plugin's other actions carry on. **Watch** counts listing the folder and reading its files apart: while files cannot be read it is broken, and new files are still tried one at a time |
| A saved setup that this version refuses (after an upgrade) | It is **refused** and never run (`SD-PLUG-103`). `/health` says so until it is deleted or corrected. A setup added again under the same name runs at once |
| The relay or the inbox bucket cannot be reached | Watched folders are still read and their files become jobs. Mail is tried again as always (`SD-MAIL-101`) |
| Any of the first three | Mail, jobs and every other plugin carry on. `/health` shows the part `engine.plugins` as `degraded`, never the container as down ([OPERATIONS.md](OPERATIONS.md#health-per-part)) |

A call's process sees only the settings of its own action and its module, for `s3` the `AWS_*` credential settings of the
platform role, the proxy and the trust store. No other setting or secret of the container.

To file a bug about a plugin: `plugins COMPANY` (its state and code), `plugin-test COMPANY NAME` (the
reason), and `report` for the support file ([UPGRADES.md](UPGRADES.md), Report a problem).

## Turn plugins on

Plugins are saved in the journal as a new kind of event, so they need **feature level 2**
([UPGRADES.md](UPGRADES.md), Feature level). Take a backup of the data folder, then:

```bash
python -m smpldoc feature-level raise
```

From then on, versions before plugins do not start on this data folder. One plugin with more than one
action needs **feature level 3**, raised the same way; at level 2, add one plugin per action
([UPGRADES.md](UPGRADES.md#feature-level)).

## Commands

```bash
python -m smpldoc plugin-kinds                          # every module, its actions and their settings
python -m smpldoc plugin-add acme scans s3 actions=watch bucket=acme-scans region=eu-west-1 watch.folder=in/ 'watch.match=\.pdf$'
python -m smpldoc plugin-test acme scans                # a live check of each action now: "ok: watch sees 3 matching files in s3://acme-scans/in/ and can read them"
python -m smpldoc plugins acme                          # each plugin and each action: loaded, broken or refused, since when, and its code
python -m smpldoc plugin-export acme > plugins.json     # every setup of the company, as a file
python -m smpldoc plugin-import acme plugins.json       # add them all; one mistake in the file adds none
python -m smpldoc plugin-delete acme scans
```

The import file is what `plugin-export` writes:

```json
{"plugins": [
  {"name": "scans", "kind": "s3",
   "settings": {"actions": "watch", "bucket": "acme-scans", "region": "eu-west-1", "watch.folder": "in/", "watch.match": "\\.pdf$"}}
]}
```

A company can have up to 20 plugins. The state that `plugins` shows is what the running container last
saw (`<data>/plugins/state.json`: names, actions, states and codes only); "not run yet" means the container
has not started with it.

## In the portal

Admins see **Admin → Plugins**. It does what the commands do, with the same checks:

- Each mailbox lists its plugins and, for each action switched on, where it looks and its state:
  **Loaded**, **Broken** (with its code), **Refused** (with the reason) or **Not run yet**. **Test** runs
  a live check of each action and shows the answer; **Delete** removes the plugin.
- **Add** shows a form for each module: its shared settings once, then a switch for each action with that
  action's settings under it. A list where a setting has fixed choices, a hint under every field. A
  mistake keeps what you typed and says what is wrong, and so does a setting filled in under an action that
  is off. There is no field for a key: a setting can only
  name a file that holds one.
- **Export as a file** downloads the mailbox's setups. **Import from a file** takes that file pasted in;
  one mistake, or a name already in use, adds none.
- Below feature level 2 the page shows how to turn plugins on and has no form.
