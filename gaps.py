"""List what needs a person for a fiscal year, as Markdown: bodies with no saved file, files that could not be saved,
and agencies the collector has not reached lately. Asks only USAspending, for its agency list.

python gaps.py data              # the year whose request is due or out
python gaps.py data --year 2027

no_document.csv gives the known reasons for a year, each with its source.
"""
import argparse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

from collect import AGENCY_LIST, MORE_AGENCIES_FILE, read_rows, request_year

HERE = Path(__file__).parent
STALE_DAYS = 7


def sort_gaps(year, documents, agencies, reasons, held):
    """Bodies with a file, then the rest as known reasons, sites that refuse, and ones still to look for."""
    year = str(year)
    saved = {d["agency_code"] for d in documents if d["fiscal_year"] == year and d["file"]}
    known = {r["agency_code"]: r for r in reasons if r["fiscal_year"] == year}
    explained, refusing, unexplained = [], [], []
    for code, name in sorted(agencies.items()):
        if code in saved:
            continue
        if code in known:
            explained.append((name, known[code]))
        elif code in held:
            refusing.append((name, held[code]))
        else:
            unexplained.append(name)
    return saved & set(agencies), explained, refusing, unexplained


def report(year, saved, explained, refusing, unexplained):
    total = len(saved) + len(explained) + len(refusing) + len(unexplained)
    lines = [f"## Fiscal year {year}: {len(saved)} of {total} bodies have a saved file", "",
             f"### To look for: {len(unexplained)}", *[f"- {name}" for name in unexplained], "",
             f"### Site refuses the collector, needs a person: {len(refusing)}",
             *[f"- {name}: {reason}" for name, reason in refusing], "",
             f"### Known reason: {len(explained)}",
             *[f"- {name}: {r['reason']}. {r['note']} [Source]({r['source']})" for name, r in explained]]
    return "\n".join(lines)


def unsaved_files(year, documents):
    """Addresses for the year that were found but have no saved file."""
    return [d for d in documents if d["fiscal_year"] == str(year) and not d["file"]]


def not_checked_lately(checked, now_utc):
    """Agencies the collector last finished more than STALE_DAYS ago: new files there would not be noticed."""
    oldest = (now_utc - timedelta(days=STALE_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [c for c in checked if c["date_checked"] < oldest]


def more_work(year, unsaved, stale):
    return "\n".join([
        "", f"### Found but not saved for {year}: {len(unsaved)}",
        *[f"- {d['agency']}: <{d['source_url']}> ({d['status']})" for d in unsaved], "",
        f"### Not checked in {STALE_DAYS} days: {len(stale)}",
        *[f"- {c['agency']}: last checked {c['date_checked'][:10]}" for c in stale]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--year", type=int, default=request_year(date.today()))
    args = parser.parse_args()
    response = requests.get(AGENCY_LIST, timeout=90)
    response.raise_for_status()
    agencies = {a["toptier_code"]: a["agency_name"] for a in response.json()["results"]}
    agencies.update({m["agency_code"]: m["agency"] for m in read_rows(MORE_AGENCIES_FILE)})
    held = {h["agency_code"]: h["reason"] for h in read_rows(HERE / "held.csv")}
    documents = read_rows(args.data / "documents.csv")
    print(report(args.year, *sort_gaps(args.year, documents, agencies, read_rows(HERE / "no_document.csv"), held)))
    print(more_work(args.year, unsaved_files(args.year, documents),
                    not_checked_lately(read_rows(args.data / "agencies.csv"), datetime.now(timezone.utc))))


if __name__ == "__main__":
    main()
