"""Opt-in audible iPhone push through the official Pushover API."""
import json
import os
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://api.pushover.net/1/messages.json"
PORTAL = "https://www.usvisascheduling.com/"


def config():
    values = tuple(os.getenv(name, "").strip() for name in ("PUSHOVER_APP_TOKEN", "PUSHOVER_USER_KEY"))
    if not all(re.fullmatch(r"[A-Za-z0-9]{30}", value) for value in values):
        raise ValueError("set PUSHOVER_APP_TOKEN and PUSHOVER_USER_KEY privately")
    return values


def send(title, message):
    token, user = config()
    data = urlencode(dict(token=token, user=user, title=title, message=message,
                          priority=1, sound="siren", url=PORTAL, url_title="Official visa booking")).encode()
    with urlopen(Request(API, data=data, method="POST"), timeout=10) as response:
        result = json.loads(response.read(4096))
        if response.status != 200 or result.get("status") != 1:
            raise ValueError("push provider did not confirm acceptance")
