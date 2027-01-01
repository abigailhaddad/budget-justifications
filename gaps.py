"""List the bodies with no saved file for a fiscal year, as Markdown. Asks only USAspending, for its agency list.

python gaps.py data              # the year whose request is due or out
python gaps.py data --year 2027

no_document.csv gives the known reasons for a year, each with its source.
"""
import argparse
from datetime import date
from pathlib import Path

import requests

from collect import AGENCY_LIST, MORE_AGENCIES_FILE, read_rows

HERE = Path(__file__).parent


def request_year(today):
    """A request for the next calendar year's fiscal year is due the first Monday in February."""
    return today.year + 1 if today.month >= 2 else today.year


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
    print(report(args.year, *sort_gaps(args.year, read_rows(args.data / "documents.csv"), agencies,
                                       read_rows(HERE / "no_document.csv"), held)))


if __name__ == "__main__":
    main()
