"""Collect agency congressional budget justifications: the files and basic metadata.

Seed list: the congressional_justification_url field of USAspending's agency list.
One request at a time. robots.txt is obeyed. A site that refuses is not asked again
in that run and is recorded as not collected.
"""
import argparse
import csv
import hashlib
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from protego import Protego

AGENCY_LIST = "https://api.usaspending.gov/api/v2/references/toptier_agencies/"
USER_AGENT = "budget-justifications-collector/0.1"
PAUSE_SECONDS = 3
MAX_REDIRECTS = 6
MAX_BYTES = 500_000_000
REFUSAL_CODES = {401, 403, 429, 451}
DOCUMENT = re.compile(r"\.(pdf|xlsx?|docx?|csv|xml|json|zip)$", re.I)
ABOUT_JUSTIFICATION = re.compile(r"justification|budget|appropriat|\bcj\b|\bcbj\b|[-_/]cj[-_.]", re.I)
FISCAL_YEAR = re.compile(r"(?:\bFY|fiscal[\s_-]*year)[\s_-]*(20\d\d|\d\d)(?!\d)", re.I)

DOCUMENT_FIELDS = ["agency_code", "agency", "fiscal_year", "title", "source_url", "found_on",
                   "status", "date_fetched", "sha256", "bytes", "file", "etag", "last_modified"]
AGENCY_FIELDS = ["agency_code", "agency", "justification_page", "status", "documents_found", "date_checked"]


class Refused(Exception):
    pass


class Site:
    """Every request goes through here: robots.txt, pauses, refusals, redirects."""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.robots = {}
        self.last_request = {}
        self.refused = {}

    def _send(self, url, pause, **kwargs):
        host = urlsplit(url).netloc.lower()
        wait = self.last_request.get(host, 0) + pause - time.time()
        if wait > 0:
            time.sleep(wait)
        response = self.session.get(url, allow_redirects=False, timeout=90, **kwargs)
        self.last_request[host] = time.time()
        return response

    def _rules(self, url):
        parts = urlsplit(url)
        host = parts.netloc.lower()
        if host not in self.robots:
            address = f"{parts.scheme}://{parts.netloc}/robots.txt"
            for _ in range(MAX_REDIRECTS):
                response = self._send(address, PAUSE_SECONDS)
                if not response.is_redirect:
                    break
                address = urljoin(address, response.headers["Location"])
            if response.status_code in REFUSAL_CODES:
                self.refused[host] = f"robots.txt answered {response.status_code}"
                raise Refused(self.refused[host])
            if response.status_code >= 500:
                raise requests.HTTPError(f"robots.txt answered {response.status_code}")
            self.robots[host] = Protego.parse(response.text if response.status_code == 200 else "")
        return self.robots[host]

    def get(self, url, headers=None, stream=False):
        for _ in range(MAX_REDIRECTS):
            host = urlsplit(url).netloc.lower()
            if host in self.refused:
                raise Refused(self.refused[host])
            rules = self._rules(url)
            if not rules.can_fetch(url, USER_AGENT):
                raise Refused("disallowed by robots.txt")
            pause = max(PAUSE_SECONDS, rules.crawl_delay(USER_AGENT) or 0)
            response = self._send(url, pause, headers=headers, stream=stream)
            challenged = "cf-mitigated" in response.headers
            if response.status_code in REFUSAL_CODES or challenged:
                self.refused[host] = f"answered {response.status_code}" + (" with a challenge" if challenged else "")
                raise Refused(self.refused[host])
            if not response.is_redirect:
                return response
            url = urljoin(url, response.headers["Location"])
        raise requests.TooManyRedirects(url)


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def agencies(site):
    response = site.get(AGENCY_LIST)
    response.raise_for_status()
    rows = response.json()["results"]
    return [r for r in rows if r["congressional_justification_url"]]


def fiscal_year(*texts):
    for text in texts:
        match = FISCAL_YEAR.search(unquote(text))
        if match:
            year = int(match.group(1))
            return str(year + 2000 if year < 100 else year)
    return ""


def bare_host(url):
    return urlsplit(url).netloc.lower().removeprefix("www.")


def links(response):
    soup = BeautifulSoup(response.content, "html.parser")
    for tag in soup.find_all("a", href=True):
        url = urldefrag(urljoin(response.url, tag["href"].strip()))[0]
        if url.startswith(("http://", "https://")):
            yield url, " ".join(tag.get_text(" ").split())


def looks_like_document(url, text):
    path = urlsplit(url).path
    return bool(DOCUMENT.search(path)) or path.endswith("/download") or bool(re.search(r"\(pdf\b", text, re.I))


def find_documents(site, start_page):
    """Documents linked from the justification page and from same-site pages one step below it."""
    response = site.get(start_page)
    if response.status_code != 200:
        return None, f"page answered {response.status_code}"
    if "html" not in response.headers.get("Content-Type", ""):
        return {response.url: ("", start_page)}, "collected"
    documents, subpages, problems = {}, {}, []
    for url, text in links(response):
        if looks_like_document(url, text):
            if ABOUT_JUSTIFICATION.search(f"{unquote(url)} {text}") or FISCAL_YEAR.search(text):
                documents.setdefault(url, (text, response.url))
        elif bare_host(url) == bare_host(response.url) and url != response.url:
            if re.search(r"justification|budget request|\bcj\b", text, re.I) or (FISCAL_YEAR.search(text) and ABOUT_JUSTIFICATION.search(f"{url} {text}")):
                subpages.setdefault(url, text)
    for page, page_text in subpages.items():
        try:
            sub = site.get(page)
        except (Refused, requests.RequestException) as error:
            problems.append(f"{page}: {error}")
            continue
        if sub.status_code != 200 or "html" not in sub.headers.get("Content-Type", ""):
            continue
        for url, text in links(sub):
            if looks_like_document(url, text) and ABOUT_JUSTIFICATION.search(f"{unquote(url)} {text} {page_text}"):
                documents.setdefault(url, (text, sub.url))
    status = "collected" if documents else "no documents found in the page's HTML"
    if problems:
        status += f"; {len(problems)} subpages not read, first: {problems[0]}"
    return documents, status


def download(site, url, folder, previous):
    """Fetch one document. Returns the metadata columns that describe the fetch."""
    headers = {}
    if previous.get("etag"):
        headers["If-None-Match"] = previous["etag"]
    elif previous.get("last_modified"):
        headers["If-Modified-Since"] = previous["last_modified"]
    response = site.get(url, headers=headers, stream=True)
    if response.status_code == 304:
        return previous
    if response.status_code != 200:
        return {"status": f"not collected: answered {response.status_code}", "date_fetched": now()}
    if "html" in response.headers.get("Content-Type", ""):
        return {"status": "not collected: got a web page instead of a file", "date_fetched": now()}
    folder.mkdir(parents=True, exist_ok=True)
    partial = folder / "partial"
    digest, size = hashlib.sha256(), 0
    with partial.open("wb") as out:
        for chunk in response.iter_content(1 << 20):
            size += len(chunk)
            if size > MAX_BYTES:
                partial.unlink()
                return {"status": "not collected: over size limit", "date_fetched": now()}
            digest.update(chunk)
            out.write(chunk)
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", unquote(urlsplit(url).path.rsplit("/", 1)[-1]))[-120:]
    target = folder / f"{digest.hexdigest()[:12]}-{name}"
    partial.rename(target)
    return {"status": "collected", "date_fetched": now(), "sha256": digest.hexdigest(), "bytes": size,
            "file": f"docs/{folder.name}/{target.name}", "etag": response.headers.get("ETag", ""),
            "last_modified": response.headers.get("Last-Modified", "")}


def read_table(path, key):
    if not path.exists():
        return {}
    with path.open(newline="") as handle:
        return {row[key]: row for row in csv.DictReader(handle)}


def write_table(path, fields, rows):
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fields, restval="")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("data"))
    parser.add_argument("--agencies", nargs="*", help="toptier codes; default is all")
    parser.add_argument("--list-only", action="store_true", help="find documents, download nothing")
    parser.add_argument("--max-new", type=int, default=10_000, help="stop downloading after this many new files")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    site = Site()
    documents = read_table(args.out / "documents.csv", "source_url")
    checked = read_table(args.out / "agencies.csv", "agency_code")
    seeds = agencies(site)
    if args.agencies:
        unknown = set(args.agencies) - {a["toptier_code"] for a in seeds}
        if unknown:
            sys.exit(f"no justification page listed for: {sorted(unknown)}")
        seeds = [a for a in seeds if a["toptier_code"] in args.agencies]

    new_files = 0
    for agency in seeds:
        code, page = agency["toptier_code"], agency["congressional_justification_url"]
        try:
            found, status = find_documents(site, page)
        except Refused as error:
            found, status = None, f"not collected: {error}"
        except requests.RequestException as error:
            found, status = None, f"not collected: {type(error).__name__}"
        for url, (title, found_on) in (found or {}).items():
            row = {"agency_code": code, "agency": agency["agency_name"], "title": title, "source_url": url,
                   "found_on": found_on, "fiscal_year": fiscal_year(title, url)}
            previous = documents.get(url, {})
            if args.list_only or new_files >= args.max_new:
                fetched = previous or {"status": "listed, not downloaded"}
            else:
                try:
                    fetched = download(site, url, args.out / "docs" / code, previous)
                except Refused as error:
                    fetched = {"status": f"not collected: {error}", "date_fetched": now()}
                except requests.RequestException as error:
                    fetched = {"status": f"not collected: {type(error).__name__}", "date_fetched": now()}
                if fetched.get("sha256") and fetched.get("sha256") != previous.get("sha256"):
                    new_files += 1
            documents[url] = {**previous, **fetched, **row}
        checked[code] = {"agency_code": code, "agency": agency["agency_name"], "justification_page": page,
                         "status": status, "documents_found": len(found or {}), "date_checked": now()}
        print(code, agency["abbreviation"], len(found or {}), status, flush=True)
        write_table(args.out / "documents.csv", DOCUMENT_FIELDS, documents.values())
        write_table(args.out / "agencies.csv", AGENCY_FIELDS, checked.values())


if __name__ == "__main__":
    main()
