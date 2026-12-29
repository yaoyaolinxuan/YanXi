"""No connection to a real Zotero instance or library."""
import json
from contextlib import closing
from http.client import HTTPMessage
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.library import bibliography, discovery, init_catalog as catalog, reference_export, zotero_local as zot
from backend.library.materials import Problem


ITEM = "ABCD2345"
FILE = "EFGH6789"
GROUP = "XYZ45678"
NAME = "附件论文 #2.pdf"


def paper(**fields):
    data = dict(key=ITEM, itemType="conferencePaper", title="Forecasting", date="2025年12月",
                creators=[{"creatorType": "author", "firstName": "Ada", "lastName": "Example"},
                          {"creatorType": "author", "name": "Big Group"},
                          {"creatorType": "editor", "name": "Ed"}], proceedingsTitle="ICML",
                abstractNote="Sample abstract.", DOI="https://doi.org/10.1000/TEST")
    return dict(key=ITEM, data={**data, **fields})


def attachment(**fields):
    data = dict(key=FILE, itemType="attachment", parentItem=ITEM, filename=NAME,
                contentType="application/pdf", linkMode="imported_file")
    return dict(key=FILE, data={**data, **fields})


class Reply:
    def __init__(self, records="", *, total=None, status=200, instance="testZotero"):
        self.status = status
        self.body = (records if isinstance(records, str) else json.dumps(records)).encode()
        self.headers = HTTPMessage()
        if total is not None:
            self.headers["Total-Results"] = str(total)
        if instance is not None:
            self.headers["Zotero-Server-ID"] = instance

    def getheader(self, key, default=None):
        return self.headers.get(key, default)

    def read(self, length):
        return self.body[:length]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


@pytest.fixture
def api(monkeypatch):
    replies, calls = [], []

    class Fake:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 23119)
            assert 0 < timeout <= 4

        def request(self, method, path, headers):
            url = urlsplit(path)
            assert method == "GET" and not url.netloc and not url.scheme
            assert headers["Zotero-API-Version"] == "3"
            calls.append((url.path, parse_qs(url.query), headers))

        def getresponse(self):
            result = replies.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        def close(self):
            pass

    monkeypatch.setattr(zot, "HTTPConnection", Fake)
    return replies, calls


def test_search_metadata_paging_and_attachments(api):
    replies, calls = api
    replies.extend([Reply([paper()], total=21),
                    Reply([attachment(), attachment(linkMode="linked_file"), attachment(parentItem=GROUP),
                           attachment(deleted=True), attachment(filename="../outside.pdf")])])
    result = zot.search("中文 & test", 2, GROUP)
    assert result["total"] == 21 and result["has_more"]
    item, = result["items"]
    assert item["id"] == "zotero:" + ITEM and item["zotero_key"] == ITEM
    assert item["authors"] == ["Ada Example", "Big Group"]
    assert (item["venue"], item["year"], item["publication_type"]) == ("ICML", 2025, "inproceedings")
    assert item["source_url"] == "https://doi.org/10.1000/test"
    assert item["attachments"] == [dict(key=FILE, title=NAME)]
    assert calls[0][0] == f"/api/users/0/collections/{GROUP}/items/top"
    assert calls[0][1] == dict(q=["中文 & test"], start=["10"], limit=["10"], sort=["dateAdded"],
                               direction=["desc"], itemType=["-note", "-annotation", "-attachment"])
    assert calls[1][0] == f"/api/users/0/items/{ITEM}/children"
    assert calls[1][2]["Zotero-Server-ID"] == "testZotero"


def test_blank_query_no_attachments_and_unavailable_children(api):
    replies, calls = api
    replies.append(Reply([{**paper(), "meta": {"numChildren": 0}}], total=1, instance=None))
    assert not zot.search("", 1)["has_more"]
    assert len(calls) == 1 and "q" not in calls[0][1]
    replies.extend([Reply([paper()]), TimeoutError()])
    result = zot.search("", 1)
    assert result["items"][0]["attachments"] == [] and "附件" in result["notice"]


def test_collection_tree(api):
    replies, calls = api
    replies.append(Reply([dict(key=GROUP, data=dict(name="B", parentCollection=ITEM)),
                          dict(key=ITEM, data=dict(name="A"))]))
    assert zot.collections() == [dict(key=ITEM, name="A"), dict(key=GROUP, name="A / B")]
    assert calls[0][0] == "/api/users/0/collections"


@pytest.mark.parametrize("response,code", [
    (Reply(status=403), "zotero_disabled"), (Reply(status=302), "zotero_invalid"),
    (Reply(status=412), "zotero_changed"), (Reply("not json"), "zotero_invalid"),
    (Reply("a" * (4*1024*1024 + 1)), "zotero_size"), (Reply({"a": "b"}), "zotero_invalid"),
    (TimeoutError(), "zotero_timeout"), (ConnectionRefusedError(), "zotero_offline")])
def test_closed_on_error(api, response, code):
    replies, calls = api
    replies.append(response)
    with pytest.raises(Problem) as exc:
        zot.search("", 1)
    assert exc.value.code == code and len(calls) == 1


def test_query_validation(api):
    for args in (("abc", False), ("abc", 0), ("x", 1, "../bad"), ("a"*301, 1), ([], 1)):
        with pytest.raises(Problem):
            zot.search(*args)
    with pytest.raises(Problem):
        zot.fetch_pdf(ITEM, "../" + FILE)
    assert not api[1]


def test_offline_export_shapes_no_local_access(api):
    csl = {"author": [{"family": "Zhang", "given": "Li"}, {"literal": "Institute"}],
           "title": "Example", "issued": {"date-parts": [[2024, 10, 2]]}, "type": "article-journal",
           "container-title": "Science", "URL": "https://arxiv.org/abs/2410.11111v3",
           "attachments": [attachment()], "key": ITEM}
    result = zot.parse_records([paper(), paper()["data"], csl, None, attachment(), {"title": ""}])
    first, second = result["items"]
    assert result["total"] == 2 and "4 条" in result["notice"] and not result["has_more"]
    assert first["id"] == zot.parse_records([paper()["data"]])["items"][0]["id"]
    assert all(len(row["id"]) == len("zotero:") + 64 and not row["zotero_key"] and
               not row["attachments"] for row in result["items"])
    assert (second["authors"], second["year"], second["venue"]) == (["Li Zhang", "Institute"], 2024, "Science")
    assert second["arxiv_id"] == "2410.11111" and second["publication_type"] == "article"
    assert not api[1]


@pytest.mark.parametrize("doi", [None, "10.1000/test"])
def test_csl_arxiv_round_trip_preserves_match_even_without_url(tmp_path, doi):
    db = tmp_path / "test.sqlite"
    catalog.init_catalog(db)
    bibliography.initialize(db)
    key = "2301.01234"
    pid = "arxiv:" + key
    catalog.upsert_paper(db, dict(id=pid, title="Forecast", short_name="Test",
                                  year=2023, venue="arXiv", doi=doi))
    entry, = reference_export.csl(db, [pid])
    assert (entry["archive"], entry["archive_location"]) == ("arXiv", key)
    entry.pop("URL", None)
    item, = zot.parse_records([entry])["items"]
    assert item["arxiv_id"] == key and item["doi"] == doi
    with closing(catalog._connect(db)) as conn:
        discovery.identify_results(conn, [item])
    assert item["personal_id"] == pid and not item["ambiguous"]


def test_citation_size_bounds_and_invalid_identifiers():
    ok = {"title": "t" * 2000, "container-title": "v" * 512,
          "author": [{"literal": "a" * 256}] * 1000, "DOI": "not-a-doi",
          "archive": "arXiv", "archive_location": "bad-id", "id": "zotero:ABCD2345"}
    result = zot.parse_records([ok, {"title": "extra " + ok["title"]},
                                paper(proceedingsTitle="v" * 513),
                                paper(creators=[{"name": "a" * 257}]),
                                paper(creators=[{"name": "a"}] * 1001),
                                paper(archive="arXiv", archive_location="2401.12345",
                                      url="https://arxiv.org/abs/2411.22222")])
    assert "5 条" in result["notice"]
    item, = result["items"]
    assert not any(item[k] for k in ("doi", "arxiv_id", "zotero_key", "source_url"))
    assert item["id"] != ok["id"] and len(item["authors"]) == 1000


@pytest.mark.parametrize("rows", [None, [], [1, "s"], [{}] * 101, [paper(title="\udfff")], [attachment()]])
def test_invalid_json_rows(rows):
    with pytest.raises(Problem) as exc:
        zot.parse_records(rows)
    assert exc.value.code == "invalid_records"


@pytest.fixture
def pdf(tmp_path, monkeypatch):
    root = tmp_path / "storage"
    folder = root / FILE
    folder.mkdir(parents=True)
    path = folder / NAME
    path.write_bytes(b"%PDF-1.4\n%%EOF")
    monkeypatch.setenv("YANXI_ZOTERO_STORAGE", str(root))
    return path


def test_attachment_bytes_and_filename(api, pdf):
    replies, calls = api
    replies.extend([Reply(paper()), Reply(attachment()), Reply(pdf.as_uri())])
    assert zot.fetch_pdf(ITEM, FILE) == (pdf.read_bytes(), NAME)
    assert [call[0] for call in calls] == [f"/api/users/0/items/{key}"
                                          for key in (ITEM, FILE, FILE + "/file/view/url")]


@pytest.mark.parametrize("change", [dict(parentItem=GROUP), dict(linkMode="linked_file"),
                                    dict(contentType="text/html"), dict(filename="../other.pdf")])
def test_stale_or_linked_attachment_is_rejected_before_file_request(api, change):
    replies, calls = api
    replies.extend([Reply(paper()), Reply(attachment(**change))])
    with pytest.raises(Problem) as exc:
        zot.fetch_pdf(ITEM, FILE)
    assert exc.value.code == "zotero_changed" and len(calls) == 2


def test_reject_external_file_and_symlink(api, tmp_path, pdf):
    replies, _ = api
    external = tmp_path / "other.pdf"
    external.write_bytes(b"%PDF-1.4\n%%EOF")
    pdf.unlink()
    pdf.symlink_to(external)
    for url in (external.as_uri(), "file://example.invalid/test.pdf", pdf.as_uri(), "https://example.invalid"):
        replies.extend([Reply(paper()), Reply(attachment()), Reply(url)])
        with pytest.raises(Problem) as exc:
            zot.fetch_pdf(ITEM, FILE)
        assert exc.value.code == "zotero_file" and str(tmp_path) not in str(exc.value)


def test_limit_and_header_validation(api, pdf, monkeypatch):
    for content, code in [(b"<html>", "invalid_pdf"), (b"%PDF-1.4\n", "file_size")]:
        api[0].extend([Reply(paper()), Reply(attachment()), Reply(pdf.as_uri())])
        monkeypatch.setattr(zot, "MAX_PDF_BYTES", 8)
        pdf.write_bytes(content)
        with pytest.raises(Problem) as exc:
            zot.fetch_pdf(ITEM, FILE)
        assert exc.value.code == code
