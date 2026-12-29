"""Offline contracts for hosted metadata services. No credentials or network required."""
import hashlib
import io
import json
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.library import metadata_sources as sources
from backend.library.materials import Problem


DOI = "10.1234/demo.1"
KEY = "test-key+?&123"


@pytest.fixture
def network(monkeypatch):
    monkeypatch.delenv("YANXI_IEEE_API_KEY", raising=False)
    monkeypatch.delenv("YANXI_WOS_API_KEY", raising=False)
    monkeypatch.setattr(sources, "_last_request", {})
    monkeypatch.setattr(sources, "_retry_after", {})
    monkeypatch.setattr(sources, "sleep", Mock())
    mock = Mock()
    monkeypatch.setattr(sources._opener, "open", mock)
    return mock


def respond(network, **payload):
    network.return_value = io.BytesIO(json.dumps(payload).encode())


def request(network, endpoint):
    req = network.call_args.args[0]
    url = urlsplit(req.full_url)
    assert url.scheme == "https" and url.netloc + url.path == endpoint
    assert network.call_args.kwargs["timeout"] > 0
    return req, {name: value[0] for name, value in parse_qs(url.query).items()}


def crossref_row():
    return {"DOI": DOI.upper(), "title": ["A <i>new</i> method"], "published": {"date-parts": [[2023, 11]]},
            "author": [{"given": "Ada", "family": "Demo"}, {"name": "Lab A"}],
            "container-title": ["Research Journal"], "type": "journal-article",
            "abstract": "<jats:p>Methods &amp; results</jats:p>"}


def test_crossref_page_and_plain_text(network):
    row = crossref_row()
    respond(network, status="ok", message={"items": [row, row, {"title": ["Incomplete"]}], "total-results": 45})
    page = sources.search("crossref", "时序 预测 & retrieval", 2, "newest")
    req, params = request(network, "api.crossref.org/works")
    assert req.get_header("X-apikey") is None
    assert params == {"query.bibliographic": "时序 预测 & retrieval", "offset": "10", "rows": "10",
                      "sort": "published", "order": "desc"}
    assert page["total"] == 45 and page["has_more"] and page["notice"]
    assert page["items"] == [dict(id="crossref:" + hashlib.sha256(DOI.encode()).hexdigest(), doi=DOI,
                                  title="A new method", authors=["Ada Demo", "Lab A"], year=2023,
                                  venue="Research Journal", publication_type="article",
                                  source_url="https://doi.org/" + DOI, abstract="Methods & results")]


def test_crossref_exact_and_absent_doi(network):
    respond(network, status="ok", message=crossref_row())
    result = sources.search("crossref", "https://doi.org/10.1234%2FDEMO.1?ref=example#info", 1, "relevance")
    assert not result["has_more"] and result["items"][0]["doi"] == DOI
    _, params = request(network, "api.crossref.org/works/10.1234%2Fdemo.1")
    assert not params
    network.side_effect = HTTPError("url", 404, "not found", {}, None)
    missing = sources.search("crossref", DOI, 1, "relevance")
    assert missing["total"] == 0 and not missing["items"] and not missing["has_more"]


def test_key_availability_and_no_unauthorized_requests(network, monkeypatch):
    monkeypatch.setenv("YANXI_IEEE_API_KEY", "  ")
    monkeypatch.setenv("YANXI_WOS_API_KEY", "bad\nheader")
    assert sources.available() == {"crossref": True, "ieee": False, "wos": False}
    for provider in ("wos", "ieee"):
        with pytest.raises(Problem) as exc:
            sources.search(provider, "predict", 1, "relevance")
        assert exc.value.code == provider + "_unconfigured"
    network.assert_not_called()


def test_ieee_local_sort_and_paging(network, monkeypatch):
    monkeypatch.setenv("YANXI_IEEE_API_KEY", KEY)
    assert sources.available() == {"crossref": True, "ieee": True, "wos": False}
    respond(network, total_records="19", articles=[
        {"article_number": "100001", "title": "Early", "publication_year": "2020"},
        {"article_number": 100002, "title": "Late", "publication_year": 2025, "doi": "doi:" + DOI,
         "authors": {"authors": [{"full_name": "A. Name"}]}, "content_type": "Conferences",
         "abstract": "Text", "publication_title": "Demo Conf", "pdf_url": "https://unrelated.invalid/"}])
    page = sources.search("ieee", "A&B", 2, "newest")
    req, params = request(network, "ieeexploreapi.ieee.org/api/v1/search/articles")
    assert params == {"apikey": KEY, "start_record": "11", "max_records": "10", "format": "json", "querytext": "A&B"}
    assert req.get_header("X-apikey") is None
    assert page["total"] == 19 and not page["has_more"] and "本页" in page["notice"]
    assert page["items"][0] == dict(id="ieee:100002", year=2025, doi=DOI, authors=["A. Name"],
                                    title="Late", publication_type="inproceedings", venue="Demo Conf",
                                    source_url="https://ieeexplore.ieee.org/document/100002", abstract="Text")
    assert KEY not in json.dumps(page)
    assert page["items"][1]["authors"] == [] and page["items"][1]["abstract"] is None


def test_wos_topic_sorting_and_links(network, monkeypatch):
    monkeypatch.setenv("YANXI_WOS_API_KEY", KEY)
    respond(network, metadata={"page": 3, "limit": 10, "total": 50}, hits=[
        {"uid": "WOS:A000900", "source": {"sourceTitle": "Example", "publishYear": 2023}, "types": ["Article"],
         "title": "Sample", "names": {"authors": [{"displayName": "Example, A"}]},
         "identifiers": {"doi": DOI}, "links": {"record": "javascript:alert(1)"}}])
    page = sources.search("wos", "forecasting", 3, "newest")
    req, params = request(network, "api.clarivate.com/apis/wos-starter/v1/documents")
    assert req.get_header("X-apikey") == KEY
    assert params == {"db": "WOS", "q": "TS=(forecasting)", "sortField": "PY+D", "page": "3", "limit": "10"}
    assert page["total"] == 50 and page["has_more"] and KEY not in json.dumps(page)
    assert page["items"] == [dict(id="wos:A000900", year=2023, title="Sample", authors=["Example, A"],
                                  source_url="https://www.webofscience.com/wos/woscc/full-record/WOS:A000900",
                                  doi=DOI, venue="Example", abstract=None, publication_type="article")]


@pytest.mark.parametrize("provider", ["ieee", "wos"])
def test_doi_does_not_accept_mismatched_hits(network, monkeypatch, provider):
    monkeypatch.setenv(sources._KEYS[provider], KEY)
    if provider == "ieee":
        respond(network, total_records=1, articles=[{"title": "A", "article_number": 1, "doi": DOI}])
    else:
        respond(network, metadata={"page": 1, "total": 1},
                hits=[{"title": "A", "uid": "WOS:1", "identifiers": {"doi": DOI}}])
    with pytest.raises(Problem, match="无法核对"):
        sources.search(provider, "10.1234/different", 1, "relevance")
    params = parse_qs(urlsplit(network.call_args.args[0].full_url).query)
    if provider == "ieee":
        assert params["doi"] == ["10.1234/different"] and "querytext" not in params
    else:
        assert params["q"] == ['DO=("10.1234/different")'] and params["sortField"] == ["RS+D"]


@pytest.mark.parametrize("provider, query, page, sort", [
    ("fake", "query", 1, "newest"), ("crossref", " ", 1, "newest"),
    ("ieee", "x" * 301, 1, "relevance"), ("wos", "a\x00b", 1, "newest"),
    ("crossref", "https://other.invalid/", 1, "relevance"), ("crossref", "doi:ab", 1, "relevance"),
    ("wos", DOI, 2, "relevance"), ("ieee", "example", True, "newest"),
    ("crossref", "example", 1001, "relevance"), ("crossref", "x", 1, "unsupported")
])
def test_invalid_arguments_never_send_queries(network, provider, query, page, sort):
    with pytest.raises(Problem) as exc:
        sources.search(provider, query, page, sort)
    assert exc.value.status == 422
    network.assert_not_called()


@pytest.mark.parametrize("failure,status", [
    (HTTPError(KEY, 403, KEY, {}, None), 403), (HTTPError(KEY, 302, KEY, {}, None), 502),
    (URLError(TimeoutError(KEY)), 504), (URLError(KEY), 503),
])
def test_redacted_network_errors(network, monkeypatch, failure, status):
    monkeypatch.setenv("YANXI_IEEE_API_KEY", KEY)
    network.side_effect = failure
    with pytest.raises(Problem) as exc:
        sources.search("ieee", "test", 1, "relevance")
    assert exc.value.status == status and KEY not in str(exc.value)
    req = network.call_args.args[0]
    assert sources._NoRedirect().redirect_request(req, None, 302, "", {}, "https://other.invalid") is None
    assert network.call_count == 1


def test_rate_limit_blocks_same_source_only(network, monkeypatch):
    monkeypatch.setenv("YANXI_WOS_API_KEY", KEY)
    network.side_effect = HTTPError(KEY, 429, KEY, {"Retry-After": "45"}, None)
    for _ in range(2):
        with pytest.raises(Problem) as exc:
            sources.search("wos", "sample", 1, "newest")
        assert exc.value.status == 429 and KEY not in str(exc.value)
    assert network.call_count == 1
    network.side_effect = None
    respond(network, status="ok", message={"total-results": 0, "items": []})
    assert sources.search("crossref", "sample", 1, "relevance")["total"] == 0


def test_max_pages_and_request_spacing(network, monkeypatch):
    monkeypatch.setattr(sources, "monotonic", lambda: 1000)
    for page in (999, 1000):
        respond(network, status="ok", message={"total-results": 15000, "items": [crossref_row()]})
        result = sources.search("crossref", "example", page, "relevance")
        assert result["has_more"] == (page < 1000)
        assert "10,000" in result["notice"]
    sources.sleep.assert_called_once_with(1)


def test_provider_key_echo_never_enters_results(network, monkeypatch):
    monkeypatch.setenv("YANXI_WOS_API_KEY", KEY)
    respond(network, metadata={"page": 1, "total": 1}, hits=[{"uid": "WOS:42", "title": "Echo " + KEY}])
    with pytest.raises(Problem) as exc:
        sources.search("wos", "example", 1, "relevance")
    assert exc.value.status == 502 and KEY not in str(exc.value)


@pytest.mark.parametrize("payload", [b"not json", b"[]", b'{"status":"failed"}', b" " * (4 * 1024 * 1024 + 1)])
def test_invalid_payloads(network, payload):
    network.return_value = io.BytesIO(payload)
    with pytest.raises(Problem) as exc:
        sources.search("crossref", "sample", 1, "relevance")
    assert exc.value.code == "crossref_invalid"
