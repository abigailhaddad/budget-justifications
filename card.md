---
pretty_name: Agency budget justifications
---

# Agency budget justifications

Documents US federal agencies publish to explain their budget requests to Congress, collected from their websites, with basic metadata. No text processing.

`documents.csv` lists each file: agency, fiscal year, title, source URL, date fetched, sha256, size and status. `agencies.csv` says what happened at each agency. Files are under `docs/`.

Incomplete. Some agencies' sites refuse the collector and are not collected. Some files are related budget or performance documents rather than the justification itself. Check the source URL before relying on a file.

Code: https://github.com/abigailhaddad/budget-justifications
