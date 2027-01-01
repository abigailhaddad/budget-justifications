"""Run with: python test_collect.py"""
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


if __name__ == "__main__":
    test_every_body_lands_in_one_list()
    test_year_page_named_without_fy()
    test_section_file_named_only_for_its_year()
    test_failure_keeps_a_saved_file()
    test_failure_without_a_file_is_recorded()
    print("ok")
