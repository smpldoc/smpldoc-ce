"""python -m smpldoc link: pair this container with the relay by a short code (docs/RELAY_PROTOCOL.md, "Linking a container").

The container asks the relay for a code, shows it, and waits while a person types it on the relay's
sign-up page. The relay then hands this container its own token, which is saved to
<data dir>/relay_token (readable by this user only) and never printed. No token is ever copied by a
person. The issued address's local part becomes the company, so mail is filed with no other setup.
Linking again replaces the token; the previous container is cut off by the relay."""
import json
import os
import tempfile
import time
import urllib.error
import urllib.request

from smpldoc import USER_AGENT
from smpldoc.adapters.http_body import NoRedirect
from smpldoc.adapters.relay_pull import validate_url

sleep = time.sleep  # tests replace it


def _post(opener, url, body, timeout=30):
    req = urllib.request.Request(url, method="POST", data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, _answer(resp.read(100_000))
    except urllib.error.HTTPError as e:
        try:
            return e.code, _answer(e.read(100_000))
        finally:
            e.close()


def _answer(raw):
    """The JSON object in an answer, or an empty one: an address that is not a relay may answer with a web page."""
    try:
        body = json.loads(raw)
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _save_token(data_dir, token):
    os.makedirs(data_dir, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-token-", dir=data_dir)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(data_dir, "relay_token"))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def link(relay_url, label, data_dir, open_store, out, err) -> int:
    validate_url(relay_url)
    base, opener = relay_url.rstrip("/"), urllib.request.build_opener(NoRedirect)
    try:
        status, start = _post(opener, base + "/v1/link", {"label": label or os.uname().nodename})
    except (urllib.error.URLError, OSError) as e:
        print(f"the relay is unreachable: {type(e).__name__}", file=err)
        return 1
    if status != 200 or not {"device_code", "user_code"} <= start.keys():
        print(f"the relay refused to start linking ({status})", file=err)
        return 1
    print(f"Open {start.get('verify_url', 'the relay sign-up page')}, sign in, and type this code:\n\n    {start['user_code']}\n\n"
          f"It expires in {int(start.get('expires_in', 600)) // 60} minutes. Waiting...", file=out)
    interval, deadline = max(int(start.get("interval", 5)), 1), time.monotonic() + int(start.get("expires_in", 600)) + 30
    while time.monotonic() < deadline:
        sleep(interval)
        try:
            status, body = _post(opener, base + "/v1/link/token", {"device_code": start["device_code"]})
        except (urllib.error.URLError, OSError):
            continue  # the network blinked: keep waiting until the code expires
        if status == 428:
            continue
        if status == 429:
            interval += 5
            continue
        if status == 410:
            print("the code expired before it was approved: run link again", file=err)
            return 1
        if status != 200 or not isinstance(body.get("token"), str) or "@" not in str(body.get("address", "")):
            print(f"the relay answered {status}: run link again", file=err)
            return 1
        _save_token(data_dir, body["token"])
        slug = body["address"].split("@", 1)[0].lower()
        store = open_store()
        try:
            if store.find_company_by_slug(slug) is None:
                store.add_company(slug, slug)
        finally:
            store.close()
        print(f"linked: {body['address']}. The token is saved in {os.path.join(data_dir, 'relay_token')}. Start the container.", file=out)
        return 0
    print("the code expired before it was approved: run link again", file=err)
    return 1
