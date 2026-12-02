"""Opt-in outbound Twilio call to one configured recipient."""
import base64
import json
import os
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree.ElementTree import Element, SubElement, tostring


def config():
    names = ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "VISA_CALL_FROM", "VISA_CALL_TO")
    sid, token, caller, recipient = (os.getenv(key, "").strip() for key in names)
    if (not re.fullmatch(r"AC[0-9a-fA-F]{32}", sid) or
            not re.fullmatch(r"[0-9a-fA-F]{32}", token) or
            not all(re.fullmatch(r"\+[1-9][0-9]{7,14}", n) for n in (caller, recipient)) or caller == recipient):
        raise ValueError("configure Twilio and a single verified E.164 recipient privately")
    return sid, token, caller, recipient


def send(message):
    sid, token, caller, recipient = config()
    response = Element("Response")
    SubElement(response, "Say").text = message
    data = urlencode({"From": caller, "To": recipient, "Timeout": 20,
                      "Twiml": tostring(response, encoding="unicode")}).encode()
    authorization = base64.b64encode(f"{sid}:{token}".encode()).decode()
    endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
    with urlopen(Request(endpoint, data=data, method="POST",
                         headers={"Authorization": f"Basic {authorization}"}), timeout=10) as result:
        item = json.loads(result.read(8192))
        if result.status != 201 or not re.fullmatch(r"CA[0-9a-fA-F]{32}", item.get("sid", "")):
            raise ValueError("call provider did not confirm acceptance")
