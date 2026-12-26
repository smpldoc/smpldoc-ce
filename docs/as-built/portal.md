# As built: the portal

The web pages people use ([decision 0003](../decisions/0003-portal-access.md)).

### `portal` 1.9.0

*Since 0.1.0.* Jobs and job moves for members; people, forward targets, plugins and the relay for admins.

- Plain HTML from the server and one stylesheet. No JavaScript, and nothing is loaded from another address.
- `local` answers only requests for localhost. `public` answers only its own `https` address, with secure cookies.
- Signed out, every page with data answers `401` with the sign-in form.
- Every form carries a token and must come from the portal's own address. Text from mail is always escaped.
- Every response has a strict content policy and is never cached.
- Admins see a line at the top when a part of the container is not working.

**Expected tests**

- `tests/test_portal_web.py` (`PortalTest`): each rule above; what members and admins may open; search, job moves and people; colours that are easy to read and use by keyboard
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
