"""Reviewed cash dividends. Only an exact subset of the pinned catalog is accepted."""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import re

from causal_engine import Action, D

CATALOG = Path(__file__).with_name("dividends_2024.json")
REVIEW_SHA256 = "00ec75c2d155ede2f3fbac5f7a0130ab871c64a802d29dc1643c7bf627fb6d32"


def reviewed_rows(raw):
    rows = json.loads(raw)
    known = json.loads(CATALOG.read_bytes())
    if hashlib.sha256(json.dumps(known, sort_keys=True).encode()).hexdigest() != REVIEW_SHA256:
        raise ValueError("Catalog changed since notice review")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty array of reviewed dividends")
    seen = set()
    for row in rows:
        if row not in known:
            raise ValueError("Dividend does not match a reviewed notice and its terms")
        key = row["code"], row["ex_date"]
        if key in seen:
            raise ValueError("Duplicate dividend")
        seen.add(key)
        published = date.fromisoformat(row["published"])
        if (str(published + timedelta(days=1)) != row["available_on"]
                or not row["available_on"] <= row["record_date"] < row["ex_date"] <= row["pay_date"]
                or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
                or not re.fullmatch(r"https://static\.cninfo\.com\.cn/finalpage/" + str(published)
                                    + r"/[0-9]+\.PDF", row["source_url"])):
            raise ValueError("Invalid notice source or chronology")
    return rows


def verify_pdf(row, body):
    if not body.startswith(b"%PDF-") or hashlib.sha256(body).hexdigest() != row["sha256"]:
        raise ValueError("Notice PDF hash mismatch for " + row["code"])


def load_actions(raw, root, sessions):
    if raw is None:
        return []
    days = sorted(sessions)
    previous = dict(zip(days[1:], days))
    actions = []
    for row in reviewed_rows(raw):
        path = root / "data/cninfo" / (row["sha256"] + ".pdf")
        if not path.is_file():
            raise ValueError("Missing notice. Run python eval/dividends.py to fetch original PDFs")
        verify_pdf(row, path.read_bytes())
        ex = row["ex_date"]
        if not days[0] < ex <= days[-1]:
            continue  # The account starts empty.
        if previous.get(ex) != row["record_date"]:
            raise ValueError("Record date must be the preceding observed session")
        actions.append(Action(row["code"], ex, row["available_on"], D(row["cash_per_share"]),
                              pay_date=row["pay_date"]))
    return actions


def fetch(root):
    import requests
    folder = root / "data/cninfo"
    folder.mkdir(parents=True, exist_ok=True)
    for row in reviewed_rows(CATALOG.read_bytes()):
        path = folder / (row["sha256"] + ".pdf")
        if path.exists():
            verify_pdf(row, path.read_bytes())
        else:
            response = requests.get(row["source_url"], timeout=30, allow_redirects=False)
            response.raise_for_status()
            verify_pdf(row, response.content)
            with path.open("xb") as handle:
                handle.write(response.content)
        print(row["code"], row["ex_date"], "verified", path.name)


if __name__ == "__main__":
    fetch(Path(__file__).resolve().parents[1])

