import hashlib
import tempfile
import unittest
from pathlib import Path
from threading import Barrier, Event
from time import monotonic, sleep
from unittest.mock import patch
from urllib.error import HTTPError

import fitz

from backend.library import init_catalog as catalog
from backend.library import paper_pdf, paper_store
from backend.shared import jobs


PREPRINT = "arxiv:2411.12345"
FORUM = "openreview:SampleForum"


def example_pdf(*, stamp="", bookmarks=True):
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 120), "Abstract\nOriginal PDF text")
        if stamp:
            page.insert_text((72, 200), stamp)
        doc.new_page().insert_text((72, 120), "References")
        if bookmarks:
            doc.set_toc([[1, "Abstract", 1], [1, "References", 2]])
        doc.set_metadata({"title": "Experimental report", "author": "Jane Doe; Lin Li"})
        return doc.tobytes()


class PaperStoreTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "shared.sqlite3"
        catalog.init_catalog(self.db)
        for pid in (PREPRINT, FORUM):
            catalog.upsert_paper(self.db, dict(id=pid, title="River sampling", short_name="Rivers",
                                               year=2024, venue="Field Studies"))
        paper_store.initialize(self.db)
        self.addCleanup(self.wait_for_workers)

    def wait_for_workers(self):
        db = self.db.resolve()
        deadline = monotonic() + 10
        while monotonic() < deadline:
            with paper_store._queue_lock:
                if not any(worker_db == db for worker_db, _ in paper_store._workers):
                    return
            sleep(0.025)
        self.fail("PDF workers did not release the temporary database")

    def wait(self, task):
        self.assertIn(task["status"], {"queued", "running", "succeeded"})
        deadline = monotonic() + 10
        while monotonic() < deadline:
            current = jobs.get_task(self.db, task["id"])
            if current["status"] in jobs.TERMINAL:
                return current
            sleep(0.025)
        self.fail("PDF job did not become terminal")

    def test_uploaded_pdf_publishes_real_assets_and_persistent_catalog_metadata(self):
        data = example_pdf()
        sha = hashlib.sha256(data).hexdigest()
        task = self.wait(paper_store.enqueue_import(self.db, data, filename="notes.pdf"))
        self.assertEqual(task["status"], "succeeded", task["error"])
        paper_id = task["result"]["paper_id"]
        self.assertEqual((paper_id, task["result"]["document_id"]), (f"local:{sha}", sha))
        self.assertEqual(paper_store.document_file(self.db, sha).read_bytes(), data)
        self.assertEqual(paper_store.document_file(self.db, sha, 2).read_bytes()[8:12], b"WEBP")
        self.assertIn(paper_id, paper_store.available_paper_ids(self.db))

        catalog.init_catalog(self.db)
        stored, = catalog.list_papers(self.db, query="notes")
        self.assertEqual(stored["id"], paper_id)
        manifest = paper_store.fulltext(self.db, paper_id)
        self.assertEqual(manifest["title"], "Experimental report")
        self.assertEqual(manifest["authors"], ["Jane Doe", "Lin Li"])
        self.assertEqual(manifest["source"]["filename"], "notes.pdf")
        self.assertEqual(manifest["source"]["kind"], "upload")
        self.assertEqual(manifest["page_count"], 2)
        self.assertIn("Original PDF text", manifest["pages"][0]["text"])
        self.assertEqual([item["page"] for item in manifest["sections"]], [1, 2])
        self.assertTrue(manifest["pages"][1]["source_url"].endswith("#page=2"))

        repeat = self.wait(paper_store.enqueue_import(self.db, data, filename="renamed.pdf"))
        self.assertEqual(repeat["result"]["paper_id"], paper_id)
        self.assertTrue(repeat["result"]["cached"])
        self.assertEqual(catalog.get_paper(self.db, paper_id)["short_name"], "notes")

    def test_oversized_page_keeps_pdf_points_when_render_is_capped(self):
        limit = paper_pdf.MAX_RENDER_SIDE
        with fitz.open() as doc:
            doc.new_page(width=limit, height=2 * limit)
            data = doc.tobytes()
        task = self.wait(paper_store.enqueue_import(self.db, data, filename="large.pdf"))
        self.assertEqual(task["status"], "succeeded", task["error"])
        page, = paper_store.fulltext(self.db, task["result"]["paper_id"])["pages"]
        self.assertEqual((page["width"], page["height"]), (limit // 2, limit))
        self.assertEqual((page["pdf_width"], page["pdf_height"]), (limit, 2 * limit))

    def test_attached_upload_retains_paper_identity_and_checks_clear_arxiv_mismatch(self):
        data = example_pdf(bookmarks=False)
        task = self.wait(paper_store.enqueue_import(self.db, data, filename="source.pdf", paper_id=PREPRINT))
        self.assertEqual(task["status"], "succeeded", task["error"])
        self.assertEqual(task["result"]["paper_id"], PREPRINT)
        self.assertEqual(paper_store.source_pdf(self.db, PREPRINT).read_bytes(), data)
        manifest = paper_store.fulltext(self.db, PREPRINT)
        self.assertEqual(manifest["title"], "River sampling")
        self.assertEqual([item["title"] for item in manifest["sections"]], ["Abstract", "References"])

        wrong = example_pdf(stamp="arXiv:2411.00002v7 [physics] 2 Aug 2023")
        task = self.wait(paper_store.enqueue_import(self.db, wrong, filename="other.pdf", paper_id=PREPRINT))
        self.assertEqual(task["status"], "failed")
        self.assertIn("2411.00002", task["error"])
        self.assertEqual(paper_store.source_pdf(self.db, PREPRINT).read_bytes(), data)
        self.assertFalse((self.db.with_name(self.db.name + ".papers") / hashlib.sha256(wrong).hexdigest()).exists())

    def test_independent_upload_uses_existing_catalog_id_when_pdf_stamps_its_arxiv_id(self):
        data = example_pdf(stamp="arXiv:2411.12345v3 [physics] 23 Jan 2023")
        task = self.wait(paper_store.enqueue_import(self.db, data, filename="downloaded.pdf"))
        self.assertEqual(task["status"], "succeeded", task["error"])
        self.assertEqual(task["result"]["paper_id"], PREPRINT)
        self.assertEqual(catalog.list_papers(self.db, query="Experimental report"), [])

    def test_independent_upload_reuses_catalog_entry_already_linked_to_same_pdf_bytes(self):
        data = example_pdf()
        attached = paper_store.enqueue_import(self.db, data, filename="original.pdf", paper_id=FORUM)
        self.assertEqual(self.wait(attached)["status"], "succeeded")

        task = self.wait(paper_store.enqueue_import(self.db, data, filename="duplicate.pdf"))
        self.assertEqual(task["status"], "succeeded", task["error"])
        self.assertEqual(task["result"]["paper_id"], FORUM)
        self.assertTrue(task["result"]["cached"])
        self.assertEqual(paper_store.fulltext(self.db, FORUM)["source"]["filename"], "original.pdf")

    def test_reimport_restores_a_trashed_paper_with_or_without_explicit_id(self):
        data = example_pdf()
        first = self.wait(paper_store.enqueue_import(self.db, data, filename="original.pdf"))
        pid = first["result"]["paper_id"]
        for explicit in (None, pid):
            catalog.set_trashed(self.db, pid, True)
            self.assertEqual(paper_store.source_pdf(self.db, pid).read_bytes(), data)
            self.assertEqual(catalog.list_papers(self.db, query=pid), [])
            task = self.wait(paper_store.enqueue_import(self.db, data, paper_id=explicit, filename="again.pdf"))
            self.assertEqual(task["status"], "succeeded")
            self.assertEqual(task["result"]["paper_id"], pid)
            self.assertTrue(task["result"]["cached"])
            self.assertEqual(catalog.list_papers(self.db, trashed=True), [])
            paper, = catalog.list_papers(self.db, query=pid)
            self.assertFalse(paper["is_trashed"])

    def test_distinct_download_destinations_reuse_bytes_and_preserve_manual_change(self):
        original = example_pdf()
        started, release = Event(), Event()

        def download(url):
            started.set()
            if not release.wait(8):
                raise TimeoutError("stalled fixture")
            return original, url, "paper.pdf"

        with patch.object(paper_store, "_download_pdf", side_effect=download) as fetch:
            first = paper_store.enqueue_fetch(self.db, PREPRINT, destination="library")
            try:
                self.assertTrue(started.wait(4))
                second = paper_store.enqueue_fetch(self.db, PREPRINT, destination="reading")
                self.assertNotEqual(first["id"], second["id"])
                catalog.set_paper_status(self.db, PREPRINT, "deep_read")
                catalog.set_paper_status(self.db, PREPRINT, "unread")
            finally:
                release.set()
            self.assertEqual(self.wait(first)["result"]["status"], "unread")
            cached = self.wait(second)["result"]
            self.assertEqual(cached["status"], "unread")
            self.assertTrue(cached["cached"])
            self.assertEqual(self.wait(paper_store.enqueue_fetch(self.db, PREPRINT, destination="reading"))
                             ["result"]["status"], "to_read")
            self.assertEqual(fetch.call_count, 1)

    def test_upload_enqueued_before_deletion_does_not_restore_paper(self):
        data = example_pdf(stamp="arXiv:2411.12345v1 [cs.LG]")
        render = paper_store.render_pdf

        def interrupt(*args, **kwargs):
            manifest = render(*args, **kwargs)
            catalog.set_trashed(self.db, PREPRINT, True)
            return manifest

        with patch.object(paper_store, "render_pdf", side_effect=interrupt):
            task = self.wait(paper_store.enqueue_import(self.db, data, filename="test.pdf",
                                                       destination="reading", batch=True))
        self.assertEqual(task["status"], "failed")
        self.assertIn("回收站", task["error"])
        self.assertTrue(catalog.get_paper(self.db, PREPRINT)["is_trashed"])
        self.assertFalse(paper_store.has_fulltext(self.db, PREPRINT))

    def test_failed_fetch_preserves_unread_and_retry_joins_only_after_success(self):
        error = catalog.CatalogProblem(502, "unavailable", "暂时无法下载")
        with patch.object(paper_store, "_download_pdf", side_effect=error):
            task = self.wait(paper_store.enqueue_fetch(self.db, PREPRINT, destination="reading"))
        self.assertEqual(task["status"], "failed")
        self.assertEqual(catalog.get_paper(self.db, PREPRINT)["status"], "unread")
        with patch.object(paper_store, "_download_pdf", return_value=(example_pdf(), "local", "test.pdf")):
            retry = self.wait(paper_store.enqueue_fetch(self.db, PREPRINT, destination="reading"))
        self.assertEqual(retry["result"]["status"], "to_read")

    def test_stale_download_does_not_queue_fetch_or_revive_trashed_paper(self):
        catalog.set_trashed(self.db, PREPRINT, True)
        with patch.object(jobs, "enqueue") as enqueue, self.assertRaises(catalog.CatalogProblem) as blocked:
            paper_store.enqueue_fetch(self.db, PREPRINT)
        enqueue.assert_not_called()
        self.assertEqual((blocked.exception.status, blocked.exception.code), (409, "in_trash"))
        self.assertTrue(catalog.get_paper(self.db, PREPRINT)["is_trashed"])

    def test_deletion_during_fetch_prevents_attaching_download(self):
        original = example_pdf()

        def download(url):
            catalog.set_trashed(self.db, PREPRINT, True)
            return original, url, "paper.pdf"

        with patch.object(paper_store, "_download_pdf", side_effect=download):
            task = self.wait(paper_store.enqueue_fetch(self.db, PREPRINT))
        self.assertEqual(task["status"], "failed")
        self.assertIn("回收站", task["error"])
        self.assertTrue(catalog.get_paper(self.db, PREPRINT)["is_trashed"])
        self.assertFalse(paper_store.has_fulltext(self.db, PREPRINT))
        self.assertFalse((paper_store._storage(self.db) / hashlib.sha256(original).hexdigest()).exists())

    def test_fetch_shares_one_queued_job_and_reuses_cached_original(self):
        data = example_pdf()
        url = "https://arxiv.org/pdf/2411.12345"

        def download(original):
            sleep(0.15)
            return data, original, "2411.12345v3.pdf"

        with patch.object(paper_store, "_download_pdf", side_effect=download) as fetch:
            first = paper_store.enqueue_fetch(self.db, PREPRINT)
            concurrent = paper_store.enqueue_fetch(self.db, PREPRINT)
            self.assertEqual(concurrent["id"], first["id"])
            task = self.wait(first)
            self.assertEqual(task["status"], "succeeded", task["error"])
            repeat = self.wait(paper_store.enqueue_fetch(self.db, PREPRINT))
            self.assertTrue(repeat["result"]["cached"])
            fetch.assert_called_once_with(url)
        manifest = paper_store.fulltext(self.db, PREPRINT)
        self.assertEqual(manifest["source"]["url"], url)
        self.assertEqual(manifest["source"]["filename"], "2411.12345v3.pdf")
        self.assertEqual(manifest["source"]["kind"], "arxiv")

    def test_local_upload_finishes_while_download_waits_and_keeps_its_attachment(self):
        downloading = Event()
        release_download = Event()
        local = example_pdf()
        remote = example_pdf(bookmarks=False)

        def download(url):
            downloading.set()
            if not release_download.wait(10):
                raise TimeoutError("Test download did not resume")
            return remote, url, "remote.pdf"

        with patch.object(paper_store, "_download_pdf", side_effect=download):
            fetch = paper_store.enqueue_fetch(self.db, PREPRINT)
            try:
                self.assertTrue(downloading.wait(5))
                upload = self.wait(paper_store.enqueue_import(self.db, local, filename="local.pdf", paper_id=PREPRINT))
                self.assertEqual(upload["status"], "succeeded", upload["error"])
                self.assertEqual(jobs.get_task(self.db, fetch["id"])["status"], "running")
            finally:
                release_download.set()
                downloaded = self.wait(fetch)

        self.assertEqual(downloaded["result"]["document_id"], upload["result"]["document_id"])
        self.assertEqual(paper_store.source_pdf(self.db, PREPRINT).read_bytes(), local)
        self.assertEqual(paper_store.fulltext(self.db, PREPRINT)["source"]["kind"], "upload")

    def test_download_ready_to_attach_does_not_replace_concurrent_upload(self):
        local = example_pdf()
        remote = example_pdf(bookmarks=False)
        remote_id = hashlib.sha256(remote).hexdigest()
        remote_assets_ready = Event()
        release_download = Event()
        publish = paper_store._render_and_publish

        def pause_remote_publication(db, document_id, *args, **kwargs):
            manifest = publish(db, document_id, *args, **kwargs)
            if document_id == remote_id:
                remote_assets_ready.set()
                if not release_download.wait(10):
                    raise TimeoutError("Test download did not resume")
            return manifest

        def download(url):
            return remote, url, "remote.pdf"

        with patch.object(paper_store, "_download_pdf", side_effect=download), \
             patch.object(paper_store, "_render_and_publish", side_effect=pause_remote_publication):
            fetch = paper_store.enqueue_fetch(self.db, PREPRINT)
            try:
                self.assertTrue(remote_assets_ready.wait(5))
                upload = self.wait(paper_store.enqueue_import(self.db, local, filename="local.pdf", paper_id=PREPRINT))
                self.assertEqual(upload["status"], "succeeded", upload["error"])
            finally:
                release_download.set()
                downloaded = self.wait(fetch)

        self.assertEqual(downloaded["result"]["document_id"], upload["result"]["document_id"])
        self.assertEqual(paper_store.source_pdf(self.db, PREPRINT).read_bytes(), local)

    def test_parallel_download_and_upload_render_shared_pdf_only_once(self):
        data = example_pdf()
        both_ready = Barrier(2)
        publish = paper_store._render_and_publish

        def publish_after_other_worker(*args, **kwargs):
            both_ready.wait(5)
            return publish(*args, **kwargs)

        def download(url):
            return data, url, "remote.pdf"

        with patch.object(paper_store, "_download_pdf", side_effect=download), \
             patch.object(paper_store, "_render_and_publish", side_effect=publish_after_other_worker), \
             patch.object(paper_store, "render_pdf", wraps=paper_store.render_pdf) as render:
            fetch = paper_store.enqueue_fetch(self.db, PREPRINT)
            upload = paper_store.enqueue_import(self.db, data, filename="local.pdf", paper_id=PREPRINT)
            fetched, uploaded = self.wait(fetch), self.wait(upload)
            self.assertEqual(fetched["status"], "succeeded", fetched["error"])
            self.assertEqual(uploaded["status"], "succeeded", uploaded["error"])
            render.assert_called_once()
        self.assertEqual(fetched["result"]["document_id"], uploaded["result"]["document_id"])
        self.assertEqual(paper_store.fulltext(self.db, PREPRINT)["source"]["kind"], "upload")
        self.assertEqual(paper_store.source_pdf(self.db, PREPRINT).read_bytes(), data)

    def test_http_rejection_surfaces_in_job_and_allows_upload(self):
        url = "https://openreview.net/pdf?id=SampleForum"
        error = HTTPError(url, 403, "Forbidden", {}, None)
        with patch.object(paper_pdf.PDF_OPENER, "open", side_effect=error):
            task = self.wait(paper_store.enqueue_fetch(self.db, FORUM))
        self.assertEqual(task["status"], "failed")
        self.assertIn("HTTP 403", task["error"])
        self.assertIn("上传", task["error"])
        self.assertFalse(paper_store.has_fulltext(self.db, FORUM))
        task = self.wait(paper_store.enqueue_import(self.db, example_pdf(), filename="sample.pdf", paper_id=FORUM))
        self.assertEqual(task["status"], "succeeded", task["error"])

    def test_invalid_upload_never_becomes_a_catalog_entry(self):
        with self.assertRaisesRegex(catalog.CatalogProblem, "PDF"):
            paper_store.enqueue_import(self.db, b"<html/>", filename="invalid.pdf")
        task = self.wait(paper_store.enqueue_import(self.db, b"%PDF-1.7\ninvalid", filename="invalid.pdf"))
        self.assertEqual(task["status"], "failed")
        self.assertEqual(catalog.list_papers(self.db, query="invalid"), [])


if __name__ == "__main__":
    unittest.main()
