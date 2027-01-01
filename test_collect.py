"""Run with: python test_collect.py"""
import threading
import time
from datetime import datetime, timezone

import collect
import gaps


def test_failure_keeps_a_saved_file():
    """Guards against a held, refusing or unreachable site turning a saved file's row back to "not collected"."""
    saved = {"status": "collected", "sha256": "abc", "file": "docs/X/abc-a.pdf", "date_fetched": "2026-01-01T00:00:00Z"}
    assert collect.after_failure(saved, collect.Refused("answered 403")) == saved
    assert collect.after_failure(saved, "ConnectionError") == saved


def test_failure_without_a_file_is_recorded():
    for previous in ({}, {"status": "not collected: answered 404", "sha256": ""}):
        assert collect.after_failure(previous, collect.Refused("answered 403"))["status"] == "not collected: answered 403"


class Page:
    def __init__(self, url, html):
        self.url, self.content = url, html.encode()


def found(url, html):
    documents = {}
    collect.page_links(Page(url, html), "", documents)
    return set(documents)


def test_year_page_named_without_fy():
    """Guards against USDA's "2027-usda-budget-explanatory-notes" page losing chapters named only for an office."""
    page = "https://www.usda.gov/congressional-justifications/2027-usda-budget-explanatory-notes"
    assert found(page, '<a href="/documents/FY-2027-Chapter-15-OIG.pdf">Office of Inspector General</a>')
    assert not collect.one_year_page("https://www.usda.gov/news/2027/01/05/budget")
    assert not collect.one_year_page("https://www.usda.gov/congressional-justifications")


def test_section_file_named_only_for_its_year():
    """Guards against the Judiciary's section files being dropped: neither address nor text says "budget"."""
    page = "https://www.uscourts.gov/governance/congressional-budget-request"
    link = '<a href="/document/section-04-salaries-expenses-fy2027.pdf">Salaries and Expenses</a>'
    assert found(page, link)
    assert not found(page, f"<nav>{link}</nav>")
    assert not found("https://www.uscourts.gov/reports", link)
    report = '<a href="/files/Agency-Financial-Report-FY-2024-508.pdf">2024</a>'
    assert not found("https://www.fcc.gov/about/strategic-plans-budget", report)


def test_every_body_lands_in_one_list():
    """Guards against a body dropping out of the gap report, or a reason from one year hiding a gap in another."""
    agencies = {"A": "Has file", "B": "Known", "C": "Refuses", "D": "Unknown", "E": "Row without a file"}
    documents = [{"agency_code": "A", "fiscal_year": "2027", "file": "a.pdf"},
                 {"agency_code": "D", "fiscal_year": "2026", "file": "d.pdf"},
                 {"agency_code": "E", "fiscal_year": "2027", "file": ""}]
    reasons = [{"agency_code": "B", "fiscal_year": "2027"}]
    held = {"C": "answered 403"}
    saved, explained, refusing, unexplained = gaps.sort_gaps(2027, documents, agencies, reasons, held)
    assert (saved, [n for n, _ in explained], [n for n, _ in refusing]) == ({"A"}, ["Known"], ["Refuses"])
    assert unexplained == ["Unknown", "Row without a file"]
    assert "Known" in gaps.sort_gaps(2028, documents, agencies, reasons, held)[3]


NOW = datetime(2027, 1, 10, tzinfo=timezone.utc)


def test_only_past_years_wait_for_a_recheck():
    """Guards against a replaced file for the current request, or a file never saved, going unnoticed for a month."""
    saved = {"sha256": "abc", "date_fetched": "2027-01-01T00:00:00Z"}
    assert collect.checked_lately(saved, "2026", NOW)
    assert not collect.checked_lately(saved, "2027", NOW)
    assert not collect.checked_lately(saved, "2028", NOW)
    assert not collect.checked_lately(saved, "", NOW)
    assert not collect.checked_lately({**saved, "sha256": ""}, "2026", NOW)
    assert not collect.checked_lately({}, "2026", NOW)
    assert not collect.checked_lately({**saved, "date_fetched": "2026-12-01T00:00:00Z"}, "2026", NOW)


class FakeSession:
    def __init__(self, log):
        self.log = log

    def get(self, url, **kwargs):
        self.log.append((url, time.monotonic()))


def ask(site, *requests_):
    log = []
    site._session = lambda: FakeSession(log)
    threads = [threading.Thread(target=site._send, args=request) for request in requests_]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return log


def test_pauses_hold_for_each_site():
    """Guards against parallel agencies breaking a site's pause, and against one slow site holding up the rest (arts.gov, Dec 31)."""
    log = ask(collect.Site(set()), ("https://a.gov/1", 0.5), ("https://a.gov/2", 0.5), ("https://a.gov/3", 0.5), ("https://b.gov/1", 0.5))
    slow = [when for url, when in log if "a.gov" in url]
    assert all(later - earlier >= 0.5 for earlier, later in zip(slow, slow[1:])), slow
    assert [when for url, when in log if "b.gov" in url][0] - slow[0] < 0.4


def test_no_waiting_past_the_time_limit():
    """Guards against a five-minute pause running past the end of the run."""
    site = collect.Site(set(), time.monotonic() + 5)
    log = ask(site, ("https://a.gov/1", 300))
    try:
        site._send("https://a.gov/2", 300)
    except collect.OutOfTime:
        assert len(log) == 1
    else:
        raise AssertionError("waited past the time limit")


def test_checklist_lists_unsaved_files_and_stale_agencies():
    """Guards against most agencies going unchecked without anyone hearing (103 of 123 on Jan 1, 2027)."""
    documents = [{"fiscal_year": "2027", "file": "", "source_url": "x"}, {"fiscal_year": "2027", "file": "a.pdf"},
                 {"fiscal_year": "2026", "file": ""}]
    assert gaps.unsaved_files(2027, documents) == documents[:1]
    checked = [{"date_checked": "2027-01-02T23:00:00Z"}, {"date_checked": "2027-01-04T00:00:00Z"}]
    assert gaps.not_checked_lately(checked, NOW) == checked[:1]


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("ok")
