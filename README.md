# Agency budget justifications

Collects the documents agencies send Congress to explain their budget requests, with basic metadata. No text processing.

Data: https://huggingface.co/datasets/abigailhaddad/budget-justifications

Seed list: the `congressional_justification_url` field of USAspending's [agency list](https://api.usaspending.gov/api/v2/references/toptier_agencies/). `pages.csv` replaces that page where it is wrong, incomplete or missing, including with other official sites that publish part of a department's justifications and with govinfo's [Congressionally Mandated Reports](https://www.govinfo.gov/app/collection/cmr). `held.csv` lists agencies whose listed page has refused the collector; nothing on that host is asked again. `more_agencies.csv` has bodies on Treasury's list of justification links that are not on USAspending's agency list.

    uv venv myenv && uv pip install --python myenv/bin/python -r requirements.txt
    myenv/bin/python collect.py --list-only          # find documents, download nothing
    myenv/bin/python collect.py --out data           # download
    myenv/bin/python collect.py --agencies 360 323   # a few agencies, by toptier code

Output: `documents.csv` (agency, fiscal year, title, source URL, date fetched, sha256, size, status), `agencies.csv` (what happened at each agency) and the files under `docs/`.

`gaps.py` lists the bodies with no saved file for a fiscal year: a known reason (`no_document.csv`), a site that refuses, or still to look for. It also lists files that were found but not saved, and agencies not checked in a week. Each run puts that list on its summary page, and a weekly Action opens an issue with it and closes the previous one.

A GitHub Action runs it daily and uploads to the dataset. Eight agencies are collected at once, with one request at a time to each site, so a site that asks for a long pause does not hold up the others. Saved files for past years are asked for again after 30 days; the current request year's files and undated ones are asked for on every run. A run stops itself after 260 minutes; agencies not reached go first in the next one. It needs an `HF_TOKEN` secret. Running it by hand takes an optional list of agency codes.

## Limits

- robots.txt is obeyed. A site that refuses is recorded as not collected, and some large agencies refuse.
- A document counts if its link or text mentions budget, justification, appropriation or a fiscal year on a justification page. On a page for one year's justification, every document outside the menus counts. Some are budget-in-brief files, board budget memos or spreadsheets rather than the justification itself.
- Two levels of subpages, at most 60 per page. Older years behind more clicks are missed. Pages that build their links with JavaScript show nothing.
- Fiscal year is read from the title, the URL or the page the file was found on, and is blank when none says.
