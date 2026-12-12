"""Commands on the machine that set up and take back control of the portal
(docs/decisions/0003-portal-access.md). Codes are printed to this terminal only, never logged."""
import os

from smpldoc.portal.accounts import AccountError, Accounts

COMMANDS = {"setup", "users", "user-add", "user-reset", "user-disable", "user-enable", "user-role", "sessions-revoke"}
USAGE = {
    "setup": "setup",
    "users": "users",
    "user-add": "user-add EMAIL NAME admin|member",
    "user-reset": "user-reset EMAIL",
    "user-disable": "user-disable EMAIL",
    "user-enable": "user-enable EMAIL",
    "user-role": "user-role EMAIL admin|member",
    "sessions-revoke": "sessions-revoke",
}
ARITY = {"setup": 0, "users": 0, "user-add": 3, "user-reset": 1, "user-disable": 1, "user-enable": 1, "user-role": 2,
         "sessions-revoke": 0}


def open_accounts(data_dir) -> Accounts:
    os.makedirs(data_dir, mode=0o700, exist_ok=True)
    return Accounts(os.path.join(data_dir, "accounts.db"))


def run_people(command, args, data_dir, out, err) -> int:
    if len(args) != ARITY[command]:
        print(f"usage: {USAGE[command]}", file=err)
        return 2
    acc = open_accounts(data_dir)
    try:
        if command == "setup":
            code = acc.new_setup_code()
            print("First-time setup code (works once, for 30 minutes):\n\n"
                  f"    {code}\n\n"
                  "Open http://localhost:<port>/setup on this machine (or your https address in public mode),\n"
                  "type the code, and create the first admin. The code is not shown again.", file=out)
        elif command == "users":
            for u in acc.list_users():
                state = "disabled" if u.disabled else ("active" if u.has_password else "invited")
                print(f"{u.email}  {u.role}  {state}  {u.name}", file=out)
        elif command == "user-add":
            code = acc.invite(args[0], args[1], args[2])
            print(f"added {args[0].lower()}. Their one-time code (3 days), for /set-password:\n\n    {code}", file=out)
        elif command == "user-reset":
            code = acc.reset_code(args[0])
            print(f"New one-time code for {args[0].lower()} (3 days), for /set-password:\n\n    {code}", file=out)
        elif command in ("user-disable", "user-enable"):
            acc.set_disabled(args[0], command == "user-disable")
            print(f"{args[0].lower()} {command.split('-')[1]}d", file=out)
        elif command == "user-role":
            acc.set_role(args[0], args[1])
            print(f"{args[0].lower()} is now {args[1]}", file=out)
        elif command == "sessions-revoke":
            print(f"ended {acc.revoke_all()} sessions: everyone signs in again", file=out)
        return 0
    except AccountError as e:
        print(str(e), file=err)
        return 1
    finally:
        acc.close()
