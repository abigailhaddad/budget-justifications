"""Run with: python test_collect.py"""
import collect


def test_failure_keeps_a_saved_file():
    """Guards against a held, refusing or unreachable site turning a saved file's row back to "not collected"."""
    saved = {"status": "collected", "sha256": "abc", "file": "docs/X/abc-a.pdf", "date_fetched": "2026-01-01T00:00:00Z"}
    assert collect.after_failure(saved, collect.Refused("answered 403")) == saved
    assert collect.after_failure(saved, "ConnectionError") == saved


def test_failure_without_a_file_is_recorded():
    for previous in ({}, {"status": "not collected: answered 404", "sha256": ""}):
        assert collect.after_failure(previous, collect.Refused("answered 403"))["status"] == "not collected: answered 403"


if __name__ == "__main__":
    test_failure_keeps_a_saved_file()
    test_failure_without_a_file_is_recorded()
    print("ok")
