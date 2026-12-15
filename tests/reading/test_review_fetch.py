"""模拟官方接口，无需联网或模型。"""
import httpx
import pytest

from backend.reading import review_archive, review_extract, review_fetch, summary
from backend.reading.review_fetch import ReviewUnavailable, fetch, normalize_notes

FORUM = "Example_01"
TITLE = "Testing an Example of Time Series Forecasting"
PAPER = {"id": "arxiv:2501.12345", "title": TITLE, "venue": "ICLR 2025"}
REVIEW = {
    "id": "Note_1", "forum": FORUM, "replyto": FORUM,
    "readers": ["everyone"], "signatures": ["ICLR.cc/2023/Conference/Paper123/Reviewer_A1"],
    "invitation": "ICLR.cc/2023/Conference/Paper123/-/Official_Review",
    "content": {"recommendation": "6: accept", "strength_and_weaknesses": "Original text."},
    "cdate": 10,
}
SUBMISSION = {"forum": FORUM, "id": FORUM, "readers": ["everyone"], "content": {"title": {"value": TITLE}}}


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(summary, "ROOT", tmp_path)
    monkeypatch.setenv("READING_REVIEW_INDEX", str(tmp_path / "missing.db"))
    monkeypatch.setenv("READING_REVIEW_ONLINE", "1")
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("不应联网"))


def _mock_requests(monkeypatch, *results):
    calls = []
    replies = iter(results)

    def get(url, *, params, timeout, follow_redirects):
        assert timeout <= 5 and not follow_redirects
        calls.append((url, params))
        result = next(replies)
        if isinstance(result, Exception):
            raise result
        request = httpx.Request("GET", url)
        if isinstance(result, int):
            return httpx.Response(result, request=request)
        return httpx.Response(200, json={"notes": result}, request=request)

    monkeypatch.setattr(httpx, "get", get)
    return calls


def test_normalize_public_notes_only():
    reply = {
        **REVIEW, "id": "Reply_1", "replyto": REVIEW["id"], "signatures": ["Conference/Authors"],
        "cdate": 11, "invitation": None, "invitations": ["Conference/-/Author_Rebuttal", "Conference/-/Edit"],
        "content": {"rebuttal": {"value": "Reply."}, "confidential": {"readers": ["committee"], "value": "X"},
                    "hidden": {"nonreaders": ["everyone"], "value": "Y"}},
        "license": "CC BY 4.0",
    }
    invalid = [{"forum": "Elsewhere"}, {"ddate": 123}, {"readers": ["committee"]},
               {"readers": None}, {"nonreaders": ["everyone"]}, {"signatures": []},
               {"invitation": "Venue/-/Private_Comment"}, {"content": {"review": {"delete": True}}}]
    raw = [reply, SUBMISSION, REVIEW, REVIEW] + [
        {**REVIEW, "id": "skip" + str(i), **patch} for i, patch in enumerate(invalid)]
    first, second = normalize_notes(FORUM, raw)
    assert first["id"] == "Note_1" and first["_kind"] == "Official_Review"
    assert first["content"]["recommendation"] == {"value": "6: accept"}
    assert first["signatures"] == REVIEW["signatures"] and not first["license"]
    assert second["replyto"] == first["id"] and second["_kind"] == "Author_Rebuttal"
    assert second["content"] == {"rebuttal": {"value": "Reply."}}
    assert second["license"] == "CC BY 4.0"


def test_exact_local_first_page_match_without_internet(monkeypatch):
    def lookup(titles, forum):
        assert titles[0] == TITLE and not forum
        return FORUM, [REVIEW]

    monkeypatch.setattr(review_archive, "lookup", lookup)
    blocks = [{"page": 1, "kind": "title", "en": TITLE.replace(" an ", "\nan ")},
              {"page": 1, "kind": "text", "en": "Private text."}]
    forum, notes = fetch({"id": "local:123", "title": "file"}, blocks)
    assert forum == FORUM and notes[0]["id"] == "Note_1"


def test_local_upload_never_queries_filename_even_with_arxiv_id(monkeypatch):
    upload = {"id": "local:123", "arxiv_id": "2501.12345", "title": "Private project draft",
              "short_name": "Private project draft", "venue": "本地上传"}
    for blocks in ([], [{"page": 1, "kind": "title", "en": "author@example.org"}]):
        with pytest.raises(ReviewUnavailable):
            fetch(upload, blocks)
    blocks = [{"page": 1, "kind": "title", "en": TITLE}]
    with pytest.raises(ReviewUnavailable):
        fetch({**upload, "arxiv_id": None}, blocks)
    calls = _mock_requests(monkeypatch, [SUBMISSION], [REVIEW])
    assert fetch(upload, blocks)[0] == FORUM
    assert calls[0][1]["term"] == TITLE and upload["title"] not in str(calls)


@pytest.mark.parametrize("signature", ["ICML.cc/2025/Conference/Paper1/Reviewer_A",
                                       "ICLR.cc/2024/Conference/Paper1/Reviewer_A"])
def test_archive_title_match_rejects_another_conference_edition(monkeypatch, signature):
    old = {**REVIEW, "signatures": [signature]}
    monkeypatch.setattr(review_archive, "lookup", lambda *args: (FORUM, [old]))
    with pytest.raises(ReviewUnavailable):
        fetch(PAPER, [], local_only=True)
    assert fetch({**PAPER, "openreview_forum": FORUM}, [], local_only=True)[0] == FORUM
    calls = _mock_requests(monkeypatch, [], [])
    with pytest.raises(ReviewUnavailable):
        fetch(PAPER, [])
    assert [params.get("term") for _, params in calls] == [TITLE, TITLE]


def test_preview_and_extraction_preserve_newer_public_thread(monkeypatch):
    second = {**REVIEW, "id": "Note_2", "signatures": ["Venue/Reviewer_B"]}
    latest = normalize_notes(FORUM, [REVIEW, second])
    review_fetch.save_public(PAPER, FORUM, latest)
    for older in ([REVIEW], [REVIEW, {**second, "content": {"review": "Earlier text."}}]):
        monkeypatch.setattr(review_archive, "lookup", lambda *args: (FORUM, older))
        assert fetch(PAPER, [], local_only=True) == fetch(PAPER, []) == (FORUM, latest)
    # 会议索引有新增记录且保留了逐篇归档的所有帖子时，预览和整理应同时看到新增内容。
    extra = {**REVIEW, "id": "Note_3", "signatures": ["Venue/Reviewer_C"]}
    monkeypatch.setattr(review_archive, "lookup", lambda *args: (FORUM, [REVIEW, second, extra]))
    expected = normalize_notes(FORUM, [REVIEW, second, extra])
    assert fetch(PAPER, [], local_only=True) == fetch(PAPER, []) == (FORUM, expected)


@pytest.mark.parametrize("paper", [{"id": "openreview:" + FORUM}, {**PAPER, "openreview_forum": FORUM}])
def test_known_id_bypasses_search(monkeypatch, paper):
    calls = _mock_requests(monkeypatch, [REVIEW])
    assert fetch(paper, [])[0] == FORUM
    assert len(calls) == 1 and calls[0][1] == {"forum": FORUM, "limit": 1000}


def test_strict_title_match_and_legacy_fallback(monkeypatch):
    candidates = [{**SUBMISSION, "id": "s1", "forum": "s1", "content": {"title": TITLE + " II"}},
                  {**SUBMISSION, "id": "comment"}, {**SUBMISSION, "content": {"title": TITLE.upper()}}]
    calls = _mock_requests(monkeypatch, [], candidates, [REVIEW])
    assert fetch(PAPER, [])[0] == FORUM
    assert [httpx.URL(url).host for url, _ in calls] == ["api2.openreview.net", "api.openreview.net",
                                                        "api.openreview.net"]
    assert calls[0][1]["term"] == TITLE


@pytest.mark.parametrize("metadata", [
    {"invitations": ["DBLP.org/-/Record"]},
    {"invitation": "DBLP.org/-/Record"},
    {"content": {"title": {"value": TITLE}, "venueid": {"value": "dblp.org/journals/CORR/2025"}}},
])
def test_dblp_index_record_is_not_another_submission(monkeypatch, metadata):
    citation = {**SUBMISSION, "id": "bib", "forum": "bib", **metadata}
    calls = _mock_requests(monkeypatch, [citation, SUBMISSION], [REVIEW])
    assert fetch(PAPER, [])[0] == FORUM
    assert calls[1][1]["forum"] == FORUM


def test_ambiguous_titles_do_not_assign_a_forum(monkeypatch):
    _mock_requests(monkeypatch, [SUBMISSION, {**SUBMISSION, "id": "another", "forum": "another"}])
    with pytest.raises(ReviewUnavailable, match="同名"):
        fetch(PAPER, [])


def test_same_title_must_match_one_conference_edition(monkeypatch):
    current = {**SUBMISSION, "content": {"title": TITLE, "venueid": {"value": "ICLR.cc/2025/Conference"}}}
    older = {**SUBMISSION, "forum": "old", "id": "old",
             "content": {"title": TITLE, "venueid": "ICLR.cc/2024/Conference"}}
    calls = _mock_requests(monkeypatch, [older, current], [REVIEW])
    assert fetch(PAPER, [])[0] == FORUM
    assert calls[1][1]["forum"] == FORUM
    for other in (current, SUBMISSION):
        _mock_requests(monkeypatch, [current, {**other, "id": "other", "forum": "other"}])
        with pytest.raises(ReviewUnavailable, match="同名"):
            fetch(PAPER, [])


def test_import_thread_filters_replies_and_checks_identity():
    note = {**SUBMISSION, "content": {"title": TITLE, "venueid": "ICLR.cc/2025/Conference"}}
    official = {**REVIEW, "content": {"overall_recommendation": {"value": 4}, "summary": "A review.",
                                      "hidden": {"readers": ["committee"], "value": "private"}}}
    comment = {**REVIEW, "id": "reply", "invitation": "Venue/-/Reply_Rebuttal_Comment",
               "replyto": REVIEW["id"], "content": {"comment": "A reply."}}
    hidden = {**REVIEW, "id": "hidden", "readers": ["committee"]}
    empty = {**official, "id": "score", "content": {"overall_recommendation": 4}}
    thread = {"note": note, "replies": [official, official, comment, hidden, empty]}
    assert review_fetch.import_thread(PAPER, thread) == 1
    forum, notes = fetch(PAPER, [], local_only=True)
    assert forum == FORUM and {n["id"] for n in notes} == {"Note_1", "reply", "score"}
    assert "private" not in str(notes)
    assert [r["rating"] for _, r in review_extract.official_reviews(notes)] == [4]
    for patch in ({"title": TITLE + " II"}, {"venue": "ICLR 2024"}, {"openreview_forum": "other"}):
        with pytest.raises(ReviewUnavailable):
            review_fetch.import_thread({**PAPER, **patch}, thread)
        with pytest.raises(ReviewUnavailable):
            fetch({**PAPER, **patch}, [], local_only=True)
    for bad in ({"note": {**note, "readers": ["committee"]}}, {"replies": [hidden, comment, empty]}):
        with pytest.raises(ReviewUnavailable):
            review_fetch.import_thread(PAPER, {**thread, **bad})
    assert fetch(PAPER, [], local_only=True) == (forum, notes)


def test_ambiguous_archive_match_will_not_fall_back_to_search(monkeypatch):
    def lookup(titles, forum):
        raise review_archive.AmbiguousTitle("同名论文对应多个论坛，无法确定审稿归属。")

    monkeypatch.setattr(review_archive, "lookup", lookup)
    with pytest.raises(ReviewUnavailable, match="多个论坛"):
        fetch(PAPER, [])


@pytest.mark.parametrize("result", [401, 403, 429, 302, httpx.ReadTimeout("timeout")])
def test_no_retries_on_challenge_rate_or_network_failure(monkeypatch, result):
    calls = _mock_requests(monkeypatch, result)
    with pytest.raises(ReviewUnavailable):
        fetch(PAPER, [])
    assert len(calls) == 1


def test_no_search_for_unverified_metadata_or_offline_mode(monkeypatch):
    for paper in ({"id": "local:private", "title": TITLE},
                  {"id": PAPER["id"], "title": "My private file name"},
                  {**PAPER, "title": "My Draft <name@example.org>"},
                  {**PAPER, "openreview_forum": "../private"}):
        with pytest.raises(ReviewUnavailable):
            fetch(paper, [])
    monkeypatch.setenv("READING_REVIEW_ONLINE", "0")
    with pytest.raises(ReviewUnavailable, match="未开启在线"):
        fetch(PAPER, [])
