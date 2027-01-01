"""Collect agency congressional budget justifications: the files and basic metadata.

Seed list: the congressional_justification_url field of USAspending's agency list.
Several agencies are collected at once, with one request at a time to each site. robots.txt is obeyed, including the
pause it asks for between requests. A site that refuses is not asked again
in that run and is recorded as not collected.

pages.csv replaces the listed page for an agency where that page is wrong, incomplete or missing.
more_agencies.csv adds bodies that send Congress a justification but are not on USAspending's list.
held.csv names agencies whose listed page has refused; nothing on that host is asked again.
--max-minutes ends the run before its time is up; the agencies not reached go first next time.
A saved file for a past year is asked for again after RECHECK_DAYS, not on every run.
"""
import argparse
import csv
import hashlib
import mimetypes
import re
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urldefrag, urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from protego import Protego

AGENCY_LIST = "https://api.usaspending.gov/api/v2/references/toptier_agencies/"
USER_AGENT = "budget-justifications-collector/0.1"
PAUSE_SECONDS = 3
MAX_REDIRECTS = 6
MAX_BYTES = 500_000_000
MAX_RESUMES = 10
PAGE_LEVELS = 2
MAX_SUBPAGES = 60
AGENCIES_AT_ONCE = 8
RECHECK_DAYS = 30
PAGES_FILE = Path(__file__).with_name("pages.csv")
MORE_AGENCIES_FILE = Path(__file__).with_name("more_agencies.csv")
HELD_FILE = Path(__file__).with_name("held.csv")
REFUSAL_CODES = {401, 403, 429, 451}
DOCUMENT = re.compile(r"\.(pdf|xlsx?|docx?|csv|xml|json|zip)$", re.I)
ABOUT_JUSTIFICATION = re.compile(r"justification|budget|appropriat|\bcj\b|\bcbj\b|[-_/]cj[-_.]", re.I)
SITE_MAP = re.compile(r"site[-_]?map[^/]*\.xml$", re.I)
FISCAL_YEAR = re.compile(r"(?:(?<![A-Za-z])FY|fiscal[\s_-]*year)[\s_-]*(20\d\d|\d\d)(?!\d)", re.I)
# Narrower than ABOUT_JUSTIFICATION: a general budget page also lists financial reports and shutdown plans.
REQUEST_PAGE = re.compile(r"justification|budget[-_]request", re.I)
# A year and a justification word in one part of an address: "/2027-usda-budget-explanatory-notes".
YEAR_IN_PAGE_ADDRESS = re.compile(
    r"(?<![\d-])20\d\d(?!\d)[^/]*(?:justification|budget|(?<![a-z])cb?j(?![a-z]))"
    r"|(?:justification|budget|(?<![a-z])cb?j(?![a-z]))[^/]*(?<!\d)20\d\d(?![\d-])", re.I)
# "2027 Congressional Budget", "budget-justification-2026.pdf". A year followed by a month or day is a date, not a match.
JUSTIFICATION_WORDS = r"(?:(?:performance|congressional|budget|justification|request|cb?j)[\s_-]+)*(?:budget|justification|cb?j)"
YEAR_BESIDE_JUSTIFICATION = re.compile(
    rf"(?<![\d-])(20\d\d)[\s_-]+{JUSTIFICATION_WORDS}(?![a-z])|(?<![a-z]){JUSTIFICATION_WORDS}[\s_-]+(20\d\d)(?!\d|[-_/]\d)", re.I)

DOCUMENT_FIELDS = ["agency_code", "agency", "fiscal_year", "title", "source_url", "found_on",
                   "status", "date_fetched", "sha256", "bytes", "file", "etag", "last_modified"]
AGENCY_FIELDS = ["agency_code", "agency", "justification_page", "status", "documents_found", "date_checked"]


class Refused(Exception):
    pass


class OutOfTime(Exception):
    pass


class Site:
    """Every request goes through here: held hosts, robots.txt, pauses, refusals, redirects."""

    def __init__(self, held_hosts, deadline=None):
        self.deadline = deadline
        self.local = threading.local()
        self.host_locks = {}
        self.robots = {}
        self.last_request = {}
        self.refused = {}
        self.held_hosts = held_hosts

    def _session(self):
        """One session for each thread: a requests session is not safe to share."""
        if not hasattr(self.local, "session"):
            self.local.session = requests.Session()
            self.local.session.headers["User-Agent"] = USER_AGENT
        return self.local.session

    def _send(self, url, pause, **kwargs):
        host = urlsplit(url).netloc.lower()
        with self.host_locks.setdefault(host, threading.Lock()):
            wait = max(0, self.last_request.get(host, float("-inf")) + pause - time.monotonic())
            if self.deadline is not None and time.monotonic() + wait >= self.deadline:
                raise OutOfTime
            time.sleep(wait)
            try:
                return self._session().get(url, allow_redirects=False, timeout=90, **kwargs)
            finally:
                self.last_request[host] = time.monotonic()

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
                if bare_host(address) in self.held_hosts:
                    raise Refused("robots.txt redirects to a held host")
            if response.status_code in REFUSAL_CODES:
                self.refused[bare_host(url)] = f"robots.txt answered {response.status_code}"
                raise Refused(self.refused[bare_host(url)])
            if response.status_code >= 500:
                raise requests.HTTPError(f"robots.txt answered {response.status_code}")
            self.robots[host] = Protego.parse(response.text if response.status_code == 200 else "")
        return self.robots[host]

    def get(self, url, headers=None, stream=False):
        for _ in range(MAX_REDIRECTS):
            host = bare_host(url)
            if host in self.held_hosts:
                raise Refused("host held after an earlier refusal, not asked")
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


def agencies(site, other_pages, more_agencies):
    """Agencies with a listed justification page or a page in pages.csv, then the bodies USAspending does not list."""
    response = site.get(AGENCY_LIST)
    response.raise_for_status()
    rows = response.json()["results"]
    clash = {r["toptier_code"] for r in rows} & {m["agency_code"] for m in more_agencies}
    if clash:
        sys.exit(f"more_agencies.csv has codes that USAspending uses: {sorted(clash)}")
    rows += [{"toptier_code": m["agency_code"], "agency_name": m["agency"], "abbreviation": m["agency_code"],
              "congressional_justification_url": None} for m in more_agencies]
    missing = set(other_pages) - {r["toptier_code"] for r in rows}
    if missing:
        sys.exit(f"pages.csv has codes that are in neither USAspending's list nor more_agencies.csv: {sorted(missing)}")
    return [r for r in rows if r["congressional_justification_url"] or r["toptier_code"] in other_pages]


def fiscal_year(*texts):
    for text in texts:
        match = FISCAL_YEAR.search(unquote(text))
        if match:
            year = int(match.group(1))
            return str(year + 2000 if year < 100 else year)
    for text in texts:
        match = YEAR_BESIDE_JUSTIFICATION.search(unquote(text))
        if match:
            return match.group(1) or match.group(2)
    return ""


def bare_host(url):
    return urlsplit(url).netloc.lower().removeprefix("www.")


def without_visit_id(url):
    """Drop emrc, a value NASA's site changes on every visit, so a file keeps one address."""
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    if not any(key == "emrc" for key, _ in query):
        return url
    return parts._replace(query=urlencode([pair for pair in query if pair[0] != "emrc"])).geturl()


def links(response):
    """Each link's address, its text, and whether it sits in the page's menu, header or footer."""
    soup = BeautifulSoup(response.content, "html.parser")
    for tag in soup.find_all("a", href=True):
        try:
            url = urldefrag(urljoin(response.url, tag["href"].strip()))[0]
            url = without_visit_id(url)
        except ValueError:
            print(f"unreadable link skipped on {response.url}: {tag['href']!r}", flush=True)
            continue
        if url.startswith(("http://", "https://")):
            yield url, " ".join(tag.get_text(" ").split()), bool(tag.find_parent(["nav", "header", "footer"]))


def looks_like_document(url, text):
    path = urlsplit(url).path
    if SITE_MAP.search(path):
        return False
    return bool(DOCUMENT.search(path)) or path.endswith(("/download", "/dl")) or bool(re.search(r"\(pdf\b", text, re.I))


def is_subpage(url, text, base_url):
    if bare_host(url) != bare_host(base_url) or url == base_url:
        return False
    if re.search(r"justification|budget request|\bcj\b", text, re.I):
        return True
    return bool(FISCAL_YEAR.search(text) and ABOUT_JUSTIFICATION.search(f"{url} {text}"))


def one_year_page(url):
    """Is this a page for one year's justification? Its files often name only an office."""
    if FISCAL_YEAR.search(url) and ABOUT_JUSTIFICATION.search(url):
        return True
    return bool(YEAR_IN_PAGE_ADDRESS.search(unquote(urlsplit(url).path)))


def names_a_year_on_a_justification_page(url, page_url):
    """"section-04-salaries-expenses-fy2027.pdf" on a page about justifications: the page gives the subject."""
    return bool(REQUEST_PAGE.search(page_url) and FISCAL_YEAR.search(unquote(url)))


def extensionless_file(url, page_url):
    """A same-site /documents/ address, which some sites (energy.gov) answer with the file itself."""
    return bare_host(url) == bare_host(page_url) and urlsplit(url).path.startswith("/documents/")


def page_links(response, page_text, documents):
    """Add the page's justification documents to documents; return the links to follow."""
    subpages = {}
    one_year = one_year_page(response.url)
    for url, text, in_menu in links(response):
        if looks_like_document(url, text) or (one_year and not in_menu and extensionless_file(url, response.url)):
            if one_year and not in_menu:
                documents.setdefault(url, (text, response.url))
            elif ABOUT_JUSTIFICATION.search(f"{unquote(url)} {text} {page_text}") or FISCAL_YEAR.search(text):
                documents.setdefault(url, (text, response.url))
            elif not in_menu and names_a_year_on_a_justification_page(url, response.url):
                documents.setdefault(url, (text, response.url))
        elif is_subpage(url, text, response.url):
            subpages.setdefault(url, text)
    return subpages


def find_documents(site, start_page):
    """Documents linked from a justification page and from same-site pages up to PAGE_LEVELS below it."""
    if looks_like_document(start_page, ""):
        return {start_page: ("", start_page)}, "collected"
    response = site.get(start_page)
    if response.status_code != 200:
        return {}, f"page answered {response.status_code}"
    if "html" not in response.headers.get("Content-Type", ""):
        return {response.url: ("", start_page)}, "collected"
    documents, problems, seen = {}, [], {start_page, response.url}
    level = page_links(response, "", documents)
    for depth in range(1, PAGE_LEVELS + 1):
        below = {}
        for page, page_text in level.items():
            if page in seen:
                continue
            if len(seen) > MAX_SUBPAGES:
                problems.append(f"stopped after {MAX_SUBPAGES} subpages")
                break
            seen.add(page)
            try:
                sub = site.get(page)
            except (Refused, requests.RequestException) as error:
                problems.append(f"{page}: {error}")
                continue
            if sub.status_code != 200 or "html" not in sub.headers.get("Content-Type", ""):
                continue
            below.update(page_links(sub, page_text, documents))
        level = below
    status = "collected" if documents else "no documents found in the page's HTML"
    if problems:
        status += f"; {len(problems)} subpages not read, first: {problems[0]}"
    return documents, status


def read_rows(path):
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def agency_pages(listed_page, other_pages, held):
    """The pages to ask for one agency. A held agency's listed page is never among them."""
    if held:
        return other_pages
    return other_pages or [listed_page]


def collect_agency(site, pages, held):
    documents, statuses = {}, []
    if held:
        statuses.append(f"listed page not asked: {held}")
    for page in pages:
        try:
            found, status = find_documents(site, page)
        except Refused as error:
            found, status = {}, f"not collected: {error}"
        except requests.RequestException as error:
            found, status = {}, f"not collected: {type(error).__name__}"
        for url, value in found.items():
            documents.setdefault(url, value)
        statuses.append(status if len(pages) == 1 else f"{page}: {status}")
    return documents, " | ".join(statuses)


def save_body(site, url, response, partial):
    """Write the response to partial. If the connection drops midway, ask for the rest from where it stopped."""
    encoded = response.headers.get("Content-Encoding", "identity") != "identity"
    version = "ETag" if response.headers.get("ETag") else "Last-Modified"
    validator = response.headers.get(version)
    length = None if encoded else response.headers.get("Content-Length")
    with partial.open("wb") as out:
        for _ in range(MAX_RESUMES + 1):
            try:
                for chunk in response.iter_content(1 << 14):
                    out.write(chunk)
                    if out.tell() > MAX_BYTES:
                        return False
                if length and out.tell() != int(length):
                    raise requests.HTTPError(f"got {out.tell()} bytes of {length}")
                return True
            except requests.exceptions.ChunkedEncodingError:
                if not length or not validator or validator.startswith("W/"):
                    raise
            print(f"{url}: dropped after {out.tell()} bytes, asking for the rest", flush=True)
            response = site.get(url, headers={"Range": f"bytes={out.tell()}-", "If-Range": validator}, stream=True)
            wanted = f"bytes {out.tell()}-{int(length) - 1}/{length}"
            if (response.status_code, response.headers.get("Content-Range"), response.headers.get(version)) != (206, wanted, validator):
                raise requests.HTTPError(f"asked for the rest of the file, answered {response.status_code} or a different file")
    raise requests.ConnectionError(f"dropped {MAX_RESUMES + 1} times")


def download(site, url, folder, previous):
    """Fetch one document. Returns the metadata columns that describe the fetch."""
    headers = {}
    if previous.get("etag"):
        headers["If-None-Match"] = previous["etag"]
    elif previous.get("last_modified"):
        headers["If-Modified-Since"] = previous["last_modified"]
    response = site.get(url, headers=headers, stream=True)
    if response.status_code == 304:
        return {**previous, "status": "collected", "date_fetched": now()}
    if response.status_code != 200:
        return {"status": f"not collected: answered {response.status_code}", "date_fetched": now()}
    if "html" in response.headers.get("Content-Type", ""):
        return {"status": "not collected: got a web page instead of a file", "date_fetched": now()}
    folder.mkdir(parents=True, exist_ok=True)
    partial = folder / "partial"
    if not save_body(site, url, response, partial):
        partial.unlink()
        return {"status": "not collected: over size limit", "date_fetched": now()}
    with partial.open("rb") as saved:
        digest = hashlib.file_digest(saved, "sha256").hexdigest()
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", unquote(urlsplit(url).path.rsplit("/", 1)[-1]))[-120:]
    if not Path(name).suffix:
        name += mimetypes.guess_extension(response.headers.get("Content-Type", "").split(";")[0]) or ""
    target = folder / f"{digest[:12]}-{name}"
    partial.rename(target)
    return {"status": "collected", "date_fetched": now(), "sha256": digest, "bytes": target.stat().st_size,
            "file": f"docs/{folder.name}/{target.name}", "etag": response.headers.get("ETag", ""),
            "last_modified": response.headers.get("Last-Modified", "")}


def request_year(today):
    """A request for the next calendar year's fiscal year is due the first Monday in February."""
    return today.year + 1 if today.month >= 2 else today.year


def checked_lately(previous, year, now_utc):
    """A saved file for a past year rarely changes, so it is left alone until RECHECK_DAYS after it was last fetched."""
    if not previous.get("sha256") or not year or int(year) >= request_year(now_utc):
        return False
    fetched = datetime.strptime(previous["date_fetched"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return now_utc - fetched < timedelta(days=RECHECK_DAYS)


def after_failure(previous, problem):
    """A refusal or failed connection does not undo a file already saved: its row stays as it was, with the date it was fetched."""
    if previous.get("sha256"):
        return previous
    return {"status": f"not collected: {problem}", "date_fetched": now()}


def read_table(path, key):
    if not path.exists():
        return {}
    with path.open(newline="") as handle:
        return {row[key]: row for row in csv.DictReader(handle)}


def read_documents(path):
    """Rows by source URL. Site maps are dropped and missing years filled in. Rows that differ only by a visit id become one, keeping one with a file."""
    documents = {}
    for url, row in read_table(path, "source_url").items():
        url = without_visit_id(url)
        if SITE_MAP.search(urlsplit(url).path):
            continue
        if url not in documents or not documents[url]["sha256"]:
            year = row["fiscal_year"] or fiscal_year(row["title"], url, row["found_on"])
            documents[url] = {**row, "source_url": url, "fiscal_year": year}
    return documents


def coverage(documents, more_codes):
    """How many agencies have a saved file of any kind, and how old the newest dated one is."""
    newest = {}
    for row in documents.values():
        if row.get("sha256"):
            newest[row["agency_code"]] = max(newest.get(row["agency_code"], ""), row["fiscal_year"])
    this_year = str(datetime.now(timezone.utc).year)
    recent = sum(year >= this_year for year in newest.values())
    undated = sum(not year for year in newest.values())
    more = len(more_codes & set(newest))
    return f"{len(newest) - more} agencies on USAspending's list and {more} others with files: {recent} have one for fiscal {this_year} or later, {undated} only undated ones"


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
    parser.add_argument("--max-minutes", type=float, help="stop asking sites for anything after this long")
    args = parser.parse_args()
    deadline = None if args.max_minutes is None else time.monotonic() + args.max_minutes * 60
    args.out.mkdir(parents=True, exist_ok=True)

    held_rows = read_rows(HELD_FILE)
    held = {row["agency_code"]: row["reason"] for row in held_rows}
    site = Site({row["host"] for row in held_rows}, deadline)
    documents = read_documents(args.out / "documents.csv")
    checked = read_table(args.out / "agencies.csv", "agency_code")
    other_pages, given = {}, {}
    for row in read_rows(PAGES_FILE):
        other_pages.setdefault(row["agency_code"], []).append(row["url"])
        given[row["url"]] = row
    more_agencies = read_rows(MORE_AGENCIES_FILE)
    seeds = agencies(site, other_pages, more_agencies)
    if args.agencies:
        unknown = set(args.agencies) - {a["toptier_code"] for a in seeds}
        if unknown:
            sys.exit(f"no justification page known for: {sorted(unknown)}")
        seeds = [a for a in seeds if a["toptier_code"] in args.agencies]

    # Longest unchecked first, so a run cut off by its time limit does not always miss the same agencies.
    seeds.sort(key=lambda agency: checked.get(agency["toptier_code"], {}).get("date_checked", ""))

    lock = threading.Lock()  # held while documents, checked or new_files change, or a table is written
    claimed = {}
    new_files = 0

    def save_tables():
        write_table(args.out / "documents.csv", DOCUMENT_FIELDS, documents.values())
        write_table(args.out / "agencies.csv", AGENCY_FIELDS, checked.values())

    def collect_one(agency):
        nonlocal new_files
        code = agency["toptier_code"]
        pages = agency_pages(agency["congressional_justification_url"], other_pages.get(code, []), held.get(code))
        found, status = collect_agency(site, pages, held.get(code))
        for url, (title, found_on) in found.items():
            previous = documents.get(url, {})
            # The first agency to list a new address owns it, including when two reach it at the same moment.
            owner = given.get(url, previous).get("agency_code") or claimed.setdefault(url, code)
            if owner != code:
                print(f"{code}: {url} belongs to agency {owner}, skipped", flush=True)
                continue
            year = given.get(url, {}).get("fiscal_year") or fiscal_year(title, url, found_on)
            row = {"agency_code": code, "agency": agency["agency_name"], "title": title, "source_url": url,
                   "found_on": found_on, "fiscal_year": year}
            if args.list_only or new_files >= args.max_new:
                fetched = previous or {"status": "listed, not downloaded"}
            elif checked_lately(previous, year, datetime.now(timezone.utc)):
                fetched = previous
            else:
                try:
                    fetched = download(site, url, args.out / "docs" / code, previous)
                except Refused as error:
                    fetched = after_failure(previous, error)
                except requests.RequestException as error:
                    print(f"{url}: {error}", flush=True)
                    fetched = after_failure(previous, type(error).__name__)
                if fetched["status"] != "collected":
                    print(f"{code}: {url}: {fetched['status']}", flush=True)
            with lock:
                if fetched.get("sha256") and fetched.get("sha256") != previous.get("sha256"):
                    new_files += 1
                documents[url] = {**previous, **fetched, **row}
        with lock:
            checked[code] = {"agency_code": code, "agency": agency["agency_name"], "justification_page": " ".join(pages),
                             "status": status, "documents_found": len(found), "date_checked": now()}
            save_tables()
        print(code, agency["abbreviation"], len(found), status, flush=True)

    unfinished, stuck, crashed = [], [], []
    with ThreadPoolExecutor(AGENCIES_AT_ONCE) as pool:
        running = [(agency["toptier_code"], pool.submit(collect_one, agency)) for agency in seeds]
        for place, (code, work) in enumerate(running):
            try:
                work.result()
            except OutOfTime:
                # Its date_checked is left as it was, so it goes first next time.
                unfinished.append(code)
                if place < AGENCIES_AT_ONCE:
                    stuck.append(code)
            except Exception:
                traceback.print_exc()
                crashed.append(code)
    save_tables()
    if unfinished:
        print(f"time limit: {len(unfinished)} of {len(seeds)} agencies not finished, they go first next run: {' '.join(unfinished)}", flush=True)
    print(coverage(documents, {row["agency_code"] for row in more_agencies}), flush=True)
    # Everything collected is saved by now. Failing the run is how a person hears about these.
    if stuck:
        sys.exit(f"started first and still did not finish within {args.max_minutes:g} minutes: {' '.join(stuck)}")
    if crashed:
        sys.exit(f"stopped by an error, shown above: {' '.join(crashed)}")


if __name__ == "__main__":
    main()
