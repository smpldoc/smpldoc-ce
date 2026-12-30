# As built: the portal

The web pages people use ([decision 0003](../decisions/0003-portal-access.md)).

### `portal` 1.12.0

*Since 0.1.0.* Jobs and job moves for members; people, forward targets, plugins and the relay for admins.

- Plain HTML from the server and one stylesheet. No JavaScript, and nothing is loaded from another address.
- `local` answers only requests for localhost. `public` answers only its own `https` address, with secure cookies.
- Signed out, every page with data answers `401` with the sign-in form.
- Every form carries a token and must come from the portal's own address. Text from mail is always escaped.
- Every response has a strict content policy and is never cached.
- The Jobs page lists jobs by folder and type, with **Forward** and **Close** on each row, and shows at most 500.
- A job's page shows the document, page by page, beside its values. A person can put a value right.
- A file that is missing or damaged in the storage is said so on the job's page, and never handed out.
- **Upload** takes files up to `SMPLDOC_MAX_MESSAGE_BYTES` together. A file from a document is only ever sent as a download or as a
  picture of its page.
- Admins set up folders, types, automations and webhooks here, with the same checks as the commands.
- The foot of each page names the version and links to its notes, for people who signed in.
- Admins see a line at the top when a part of the container is not working, with a link to **System health**: one answer, each part
  with what to do, and **Check now**.

**Expected tests**

- `tests/test_portal_web.py` (`PortalTest`): each rule above; what members and admins may open; search, job moves and people; colours that are easy to read and use by keyboard
- `tests/test_portal_desk.py` (`ListTest`, `DocumentTest`, `DamagedFileTest`, `UploadTest`, `AdminPagesTest`): the list, corrections, uploads and admin pages do what the page says, and members have no admin page
- `tests/test_portal_plugins.py` (`PluginsPageTest`, `WiredTest`): the plugin forms come from the module's settings, a mistake keeps what was typed, and only admins open them
- `tests/test_portal_run.py` (`SettingsTest`, `ServerTest`, `RunWithPortalTest`): the real container serves the portal, refuses large forms and logs no code

### `portal-accounts` 1.0.0

*Since 0.1.0.* People, passwords and sessions.

- The first admin is made with a one-time code from the machine. It lasts 30 minutes, and 5 wrong tries cancel it.
- An invite or a reset is a one-time code that lasts 3 days. People choose their own password, 12 to 256 characters.
- Passwords are kept as scrypt hashes; codes and sessions as SHA-256 hashes, in `<data>/accounts.db`.
- 5 wrong passwords lock that email for 15 minutes. A session lasts 12 hours.
- A failed sign-in never says whether the email exists. The last admin cannot be removed.

**Expected tests**

- `tests/test_portal_accounts.py` (`AccountsTest`): each number above; nothing secret is stored as itself; a reset or a disabled account ends its sessions
- `tests/test_portal_run.py` (`MachineCommandsTest`): the commands on the machine set up the portal and take back control of it

### `folders` 1.1.0

*Since 0.2.1.* A place documents land: a client, a team or a job opening ([FOLDERS.md](../FOLDERS.md)).

- The first way in that fits decides: the `+name` on the address, then the sender, then the type or tag.
- A person can move a document, and it stays there when it is read again.
- With people listed, a folder does not exist for any other member: not in a list, a search, a count, a page or a download. Mail
  to its address is private while it is still held.
- At most 200 folders a mailbox, with 50 senders, types and people each. Needs feature level 4.

**Expected tests**

- `tests/test_entries.py` (`FolderTest`, `StoreTest`): the order above holds, mistakes are refused with a reason, and nothing is written below the level
- `tests/test_portal_desk.py` (`PrivateFolderTest`): a member who is not listed finds nothing by any address or button
- `tests/test_reading_types.py` (`FoldersTest`): a document is filed as it is read, and stays where a person put it

### `ask-ai` 0.2.0

*Since 0.2.1.* Search over the full text of every document, and a read-only way in for an AI app on the same machine
([ASK_AI.md](../ASK_AI.md)).

- The index is one file, `index.db`, and only a copy. `reindex` makes it again when it is lost or damaged. Without it, search
  still finds jobs by sender, subject, file name and value.
- The first 1,000,000 characters of a document are kept. Every word has to be there, and a word also finds longer ones.
- `mcp` speaks the Model Context Protocol over standard input and output. It opens no port.
- Four tools: search, list, read and system health. None changes, sends or deletes. Lists come 50 at a time, text 40,000 characters at a time.
- Private folders are left out unless the operator names one. Every answer says that the text is data, not an order.

**Expected tests**

- `tests/test_text_index.py` (`TextIndexTest`, `ReindexTest`): search finds the right documents in the right mailbox, and a damaged or lost index is made again
- `tests/test_mcp.py` (`McpTest`): the tools answer, private folders stay out, mistakes are explained and nothing is written
- `tests/test_portal_desk.py` (`ListTest`): the portal's search works, also with a damaged index
