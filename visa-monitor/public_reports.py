"""Parse only the visible public tables; never read sign-in-only data."""
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import re
from zoneinfo import ZoneInfo

UTC = timezone.utc
INDIA = ZoneInfo("Asia/Kolkata")
WINDOW = timedelta(minutes=20)
VAC = "VAC biometrics"
INTERVIEW = "consular interview"
CVS = "https://www.checkvisaslots.com/latest-us-visa-availability/h-1b-regular/"
SLOTWATCH = "https://www.slotwat.ch/live?city=all&hours=24&kind=all&page=1&q=&sort=recent&visa=h1b&from=&to="


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.rows = self.row = self.cell = None
        self.skip = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip = True
        elif tag == "table":
            self.rows = []
        elif tag == "tr" and self.rows is not None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_data(self, text):
        if self.cell is not None and not self.skip:
            self.cell.append(text)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = False
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif tag == "table" and self.rows is not None:
            self.tables.append(self.rows)
            self.rows = None


def cvs_rows(document, now):
    parser = Tables()
    parser.feed(document)
    for table in parser.tables:
        if not table or table[0][:4] != [
            "Visa Location", "Visa Type", "Earliest Date", "Slots on Earliest Date"
        ] or len(table[0]) < 7 or table[0][5] != "Last Seen At":
            continue
        out = []
        for row in table[1:]:
            if len(row) < 7 or row[1] != "H-1B (Regular)":
                continue
            stage = {"HYDERABAD VAC": VAC, "HYDERABAD OFC": VAC, "HYDERABAD": INTERVIEW}.get(row[0])
            if not stage:
                continue
            if not row[4].isdecimal() or int(row[4]) < 1:
                continue
            try:
                stamp = datetime.strptime(row[5], "%d %b %Y, %I:%M %p").replace(tzinfo=UTC)
                day = None if row[2].upper() == "LOGIN" else datetime.strptime(row[2], "%d %b, %y").date()
            except ValueError:
                continue
            if timedelta(0) <= now - stamp <= WINDOW and (day is None or day > now.astimezone(INDIA).date()):
                out.append((day, stamp, int(row[4]), stage,
                            int(row[3]) if row[3].isdecimal() else None))
        return out
    raise ValueError("unrecognized CheckVisaSlots public table")


def slotwatch_rows(document, now):
    parser = Tables()
    parser.feed(document)
    for table in parser.tables:
        if not table or table[0][:5] != [
            "Post / Consulate", "Type", "Visa Category", "Earliest Available Date", "Seen At (your time)"
        ]:
            continue
        out = []
        for row in table[1:]:
            if len(row) < 5 or row[0] != "Hyderabad" or row[2] != "H1B":
                continue
            stage = {"OFC Biometrics": VAC, "Interview": INTERVIEW}.get(row[1])
            if not stage:
                continue
            # Require absolute day, clock and an explicit IST timezone, never a relative age.
            seen = re.match(r"^(\d{1,2} [A-Za-z]{3,4}), (\d{1,2}:\d{2} [ap]m) IST(?:\s|$)", row[4])
            appt = re.match(r"^(\d{1,2} [A-Za-z]{3,4} \d{4})(?:\s+(\d+)\s+(?:new\s+)?dates?)?$", row[3])
            if not seen or not appt:
                continue
            india_year = now.astimezone(INDIA).year
            try:
                day = datetime.strptime(appt[1].replace("Sept", "Sep"), "%d %b %Y").date()
                candidates = [
                    datetime.strptime(f"{seen[1]} {year} {seen[2]}".replace("Sept", "Sep"), "%d %b %Y %I:%M %p")
                    .replace(tzinfo=INDIA).astimezone(UTC)
                    for year in (india_year - 1, india_year, india_year + 1)
                ]
            except ValueError:
                continue
            count = int(appt[2] or 1)
            for stamp in candidates:
                if count > 0 and timedelta(0) <= now - stamp <= WINDOW and day > now.astimezone(INDIA).date():
                    out.append((day, stamp, count, stage, None))
        return out
    raise ValueError("unrecognized SlotWatch public table")
