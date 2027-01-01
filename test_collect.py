"""Run with: python test_collect.py"""
import collect


def test_refusal_keeps_a_saved_file():
    """Guards against a held or refusing site turning a saved file's row back to "not collected"."""
    saved = {"status": "collected", "sha256": "abc", "file": "docs/X/abc-a.pdf", "date_fetched": "2026-01-01T00:00:00Z"}
    assert collect.after_refusal(saved, collect.Refused("answered 403")) == saved


def test_refusal_without_a_file_is_recorded():
    for previous in ({}, {"status": "not collected: answered 404", "sha256": ""}):
        assert collect.after_refusal(previous, collect.Refused("answered 403"))["status"] == "not collected: answered 403"


if __name__ == "__main__":
    test_refusal_keeps_a_saved_file()
    test_refusal_without_a_file_is_recorded()
    print("ok")
