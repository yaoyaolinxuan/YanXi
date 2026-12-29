"""Batch imports preserve the catalog and never replace an existing PDF."""
import hashlib
from time import monotonic, sleep

import pytest

from backend.library import init_catalog as catalog, paper_store
from backend.shared import jobs
from tests.library.test_paper_store import example_pdf


@pytest.fixture
def db(tmp_path):
    path = (tmp_path / "batch.sqlite3").resolve()
    catalog.init_catalog(path)
    paper_store.initialize(path)
    yield path
    deadline = monotonic() + 10
    while monotonic() < deadline:
        with paper_store._queue_lock:
            if not any(worker_db == path for worker_db, _ in paper_store._workers):
                return
        sleep(0.025)
    pytest.fail("Batch worker did not release the temporary database")


def wait(db, task, expected="succeeded"):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        result = jobs.get_task(db, task["id"])
        if result["status"] in jobs.TERMINAL:
            assert result["status"] == expected, result["error"]
            return result["result"]
        sleep(0.025)
    pytest.fail("Batch job did not finish")


def batch(db, content, expected="imported", filename="paper.pdf"):
    result = wait(db, paper_store.enqueue_import(db, content, filename=filename, batch=True))
    assert result["import_status"] == expected
    return result["paper_id"]


def test_duplicate_keeps_existing_status_filename_and_pdf(db):
    content = example_pdf()
    pid = batch(db, content)
    catalog.set_paper_status(db, pid, "deep_read")
    assert batch(db, content, "duplicate", "renamed.pdf") == pid
    catalog.set_trashed(db, pid, True)
    assert batch(db, content, "restored", "again.pdf") == pid
    assert catalog.get_paper(db, pid)["status"] == "deep_read"
    assert paper_store.fulltext(db, pid)["source"]["filename"] == "paper.pdf"
    assert paper_store.source_pdf(db, pid).read_bytes() == content
    assert len(catalog.list_papers(db)) == 1


def test_batch_prefers_live_attachment_over_trashed_alias(db):
    content = example_pdf()
    live = batch(db, content)
    alias = "arxiv:2411.12345"
    catalog.upsert_paper(db, dict(id=alias, title="River sampling", short_name="Rivers",
                                  year=2024, venue="Field Studies"))
    wait(db, paper_store.enqueue_import(db, content, filename="alias.pdf", paper_id=alias))
    catalog.set_trashed(db, alias, True)
    assert batch(db, content, "duplicate") == live
    assert catalog.get_paper(db, alias)["is_trashed"]
    assert paper_store.fulltext(db, alias)["source"]["filename"] == "alias.pdf"


@pytest.mark.parametrize("pid", ["arxiv:2411.12345", "doi:10.48550/arxiv.2411.12345", "doi:10.48550/arxiv.2411.12345v1"])
def test_conflict_preserves_original_and_allows_explicit_single_file_replacement(db, pid):
    catalog.upsert_paper(db, dict(id=pid, title="River sampling", short_name="Rivers",
                                  year=2024, venue="Field Studies"))
    original = example_pdf(stamp="arXiv:2411.12345v1 [cs.LG]")
    revision = example_pdf(stamp="arXiv:2411.12345v3 [cs.LG]")
    assert batch(db, original) == pid
    for trashed in (False, True):
        catalog.set_trashed(db, pid, trashed)
        assert batch(db, revision, "conflict") == pid
        assert catalog.get_paper(db, pid)["is_trashed"] is trashed
    assert paper_store.source_pdf(db, pid).read_bytes() == original
    assert not (paper_store._storage(db) / hashlib.sha256(revision).hexdigest()).exists()
    with pytest.raises(catalog.CatalogProblem, match="批量导入"):
        paper_store.enqueue_import(db, revision, filename="v3.pdf", batch=True, paper_id=pid)
    wait(db, paper_store.enqueue_import(db, revision, filename="v3.pdf", paper_id=pid))
    # Even with an old rendered copy on disk, check the current association first.
    assert batch(db, original, "conflict") == pid
    assert paper_store.source_pdf(db, pid).read_bytes() == revision
    assert len(catalog.list_papers(db)) == 1


def test_arxiv_doi_without_arxiv_column_validates_download_identity(db, monkeypatch):
    pid = "doi:10.48550/arxiv.2411.12345"
    catalog.upsert_paper(db, dict(id=pid, title="River sampling", short_name="Rivers",
                                  year=2024, venue="Field Studies"))
    wrong = example_pdf(stamp="arXiv:2411.12346v2 [cs.LG]")
    correct = example_pdf(stamp="arXiv:2411.12345v3 [cs.LG]")
    responses = iter([wrong, correct])
    calls = []

    def download(url):
        calls.append(url)
        return next(responses), url, None

    monkeypatch.setattr(paper_store, "_download_pdf", download)
    wait(db, paper_store.enqueue_fetch(db, pid), "failed")
    assert not paper_store.has_fulltext(db, pid)
    assert not (paper_store._storage(db) / hashlib.sha256(wrong).hexdigest()).exists()
    assert wait(db, paper_store.enqueue_fetch(db, pid))["paper_id"] == pid
    assert paper_store.source_pdf(db, pid).read_bytes() == correct
    assert calls == ["https://arxiv.org/pdf/2411.12345"] * 2


def test_non_arxiv_doi_is_not_a_pdf_source(db):
    pid = "doi:10.48550/arxiv.2411.12345.example"
    catalog.upsert_paper(db, dict(id=pid, title="River sampling", short_name="Rivers",
                                  year=2024, venue="Field Studies"))
    with pytest.raises(catalog.CatalogProblem, match="来源"):
        paper_store.enqueue_fetch(db, pid)


def test_failed_file_does_not_block_next_pdf_with_the_same_name(db):
    first = batch(db, example_pdf())
    wait(db, paper_store.enqueue_import(db, b"%PDF-1.7\ninvalid", filename="paper.pdf", batch=True), "failed")
    second = batch(db, example_pdf(bookmarks=False))
    assert first != second
    assert len(catalog.list_papers(db)) == 2
    assert not list((paper_store._storage(db) / ".incoming").iterdir())


def test_each_batch_upload_has_a_distinct_outcome_even_when_queued_together(db, monkeypatch):
    content = example_pdf()
    with monkeypatch.context() as patch:
        patch.setattr(paper_store, "_start_worker", lambda *args: None)
        a = paper_store.enqueue_import(db, content, filename="first.pdf", batch=True)
        b = paper_store.enqueue_import(db, content, filename="second.pdf", batch=True)
        single = paper_store.enqueue_import(db, content, filename="single.pdf")
    assert len({a["id"], b["id"], single["id"]}) == 3
    paper_store.initialize(db)
    assert wait(db, a)["import_status"] == "imported"
    assert wait(db, b)["import_status"] == "duplicate"
    assert "import_status" not in wait(db, single)
    assert len(catalog.list_papers(db)) == 1
