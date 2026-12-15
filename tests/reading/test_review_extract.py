import json
from unittest.mock import Mock

import pytest

from backend.reading import review_extract as reader


PAPER = {"id": "arxiv:1234.12345"}
FORUM = "forum"


def post(key, signature, parent=FORUM, kind="Official_Comment", forum=FORUM, **fields):
    return {"id": key, "forum": forum, "replyto": parent, "_kind": kind,
            "signatures": [f"Conference/Paper/{signature}"], "cdate": 0,
            "content": {k: {"value": v} for k, v in fields.items()}}


def point(kind, text, review_id, issue_quote, response=None, note_id=None, quote=None):
    return dict(type=kind, text=text, review_id=review_id, issue_quote=issue_quote,
                response=response, note_id=note_id, quote=quote)


@pytest.fixture(autouse=True)
def model(monkeypatch):
    mock = Mock(side_effect=RuntimeError("模拟模型离线"))
    monkeypatch.setattr(reader, "call_json", mock)
    return mock


def test_review_tree_and_sources(model):
    notes = [
        post("review", "Reviewer_aa", kind="Official_Review", rating="8: accept",
             weaknesses="Small dataset.", questions="How many seeds? What optimizer?"),
        post("a1", "Authors", "review", comment="We ran five seeds."),
        post("next", "Reviewer_aa", "a1", comment="Which seeds?"),
        post("a2", "Authors", "next", kind="Author_Rebuttal", rebuttal="We used seeds 1 to 5."),
        post("other", "Reviewer_bb", "review", comment="Another reviewer."),
        post("a3", "Authors", "other", comment="Not part of this thread."),
        post("a4", "Authors", "missing", comment="Orphan answer."),
        post("a5", "Authors", "review", forum="different", comment="Another paper."),
        post("a6", "Authors", comment="General answer."),
        post("meta", "Area_Chair_1", kind="Meta_Review", metareview="Useful results."),
        post("decision", "Program_Chairs", kind="Decision", decision="Accept (poster)"),
    ]

    def generate(prompt, schema, **kwargs):
        data = json.loads(prompt.splitlines()[-1])
        if schema is reader.META_SCHEMA:
            assert data["meta"] == "Useful results."
            return {"meta": "结果有价值。"}
        assert schema is reader.SCHEMA
        assert [p["id"] for p in data["thread"]] == ["review", "a1", "next", "a2"]
        return {"points": [
            point("W", "数据集较小。", "review", "Small dataset."),
            point("Q", "使用多少个随机种子？", "review", "How many seeds?", "五个。", "a1", "five seeds"),
            point("Q", "用什么优化器？", "review", "What optimizer?"),
            point("R", "具体哪些种子？", "next", "Which seeds?", "一至五。", "a2", "seeds 1 to 5"),
        ]}

    model.side_effect = generate
    review, sources, partial = reader.extract(PAPER, FORUM, list(reversed(notes)))
    assert not partial
    assert review == {
        "paper_id": PAPER["id"], "forum_url": "https://openreview.net/forum?id=forum",
        "decision": "Accept (poster)", "meta": "结果有价值。",
        "reviews": [{"reviewer": "aa", "rating": 8, "points": [
            {"id": "W1", "text": "数据集较小。", "response": None},
            {"id": "Q1", "text": "使用多少个随机种子？", "response": "五个。"},
            {"id": "Q2", "text": "用什么优化器？", "response": None},
            {"id": "R1", "text": "具体哪些种子？", "response": "一至五。"},
        ]}],
    }
    assert sources["aa"]["issues"]["R1"] == {"note_id": "next", "quote": "Which seeds?"}
    assert sources["aa"]["issues"]["Q2"] == {"note_id": "review", "quote": "What optimizer?"}
    assert sources["aa"]["review"] == "review"
    assert sources["aa"]["points"] == {
        "Q1": {"note_id": "a1", "quote": "five seeds"},
        "R1": {"note_id": "a2", "quote": "seeds 1 to 5"},
    }


@pytest.mark.parametrize("note_id,quote", [
    ("r1", "How many seeds?"), ("wrong", "Other reviewer answer"),
    ("reply", "The reply never contained this"), ("next_reply", "Reply to follow-up"),
])
def test_reject_unverified_pair_and_keep_only_originals(model, note_id, quote):
    notes = [
        post("r1", "Reviewer_aa", kind="Official_Review", questions="How many seeds?"),
        post("r2", "Reviewer_bb", kind="Official_Review", questions="Was it repeated?"),
        post("reply", "Authors", "r1", comment="We ran five seeds."),
        post("next", "Reviewer_aa", "reply", comment="A follow-up."),
        post("next_reply", "Authors", "next", comment="Reply to follow-up"),
        post("wrong", "Authors", "r2", comment="Other reviewer answer"),
    ]
    model.side_effect = None
    model.return_value = {"points": [
        point("Q", "种子数？", "r1", "How many seeds?", "未验证的回答", note_id, quote),
    ]}
    review, sources, partial = reader.extract(PAPER, FORUM, notes)
    assert partial
    assert sources["aa"]["points"]["Q1"]["note_id"] == "reply"
    assert sources["bb"]["points"]["Q1"]["note_id"] == "wrong"
    assert review["reviews"][0]["points"][0]["response"] == "We ran five seeds."
    assert review["reviews"][1]["points"][0]["response"] == "Other reviewer answer"


def test_offline_v1_and_unanswered_or_orphan_comments():
    notes = [
        post("review", "AnonReviewer1", kind="Official_Review",
             strength_and_weaknesses="Few baselines.", recommendation="6: marginally above"),
        post("a1", "Authors", "missing", comment="Unrelated material."),
        post("decision", "Program_Chairs", kind="Decision", decision="Accept: poster",
             **{"metareview:_summary,_strengths_and_weaknesses": "Well motivated."}),
    ]
    review, sources, partial = reader.extract(PAPER, FORUM, notes)
    assert partial and review["meta"] == "Well motivated."
    assert review["decision"] == "Accept: poster"
    assert review["reviews"] == [{"reviewer": "1", "rating": 6, "points": [
        {"id": "Q1", "text": "Few baselines.", "response": None}]}]
    assert sources == {"1": {"review": "review", "points": {}}}


def test_no_reviews_does_not_invent_a_review(model):
    notes = [post("comment", "Authors", comment="Thank you for the suggestions.")]
    review, sources, partial = reader.extract(PAPER, FORUM, notes)
    assert review["reviews"] == [] and not sources and not partial
    model.assert_not_called()


def test_bad_quote_does_not_discard_other_chinese_points(model):
    notes = [
        post("review", "Reviewer_R", kind="Official_Review", questions="Seeds used? Which datasets?"),
        post("reply", "Authors", "review", comment="Five seeds\nwere used."),
    ]
    model.side_effect = None
    model.return_value = {"points": [
        point("Q", "随机种子？", "review", "Seeds used?", "五个种子。", "reply", "Five seeds were used."),
        point("Q", "数据集？", "review", "Which datasets?", "凭空编造。", "reply", "Not in the response."),
        point("Q", "不存在的问题。", "review", "Question not present."),
    ]}
    review, sources, partial = reader.extract(PAPER, FORUM, notes)
    assert partial
    assert review["reviews"][0]["points"] == [
        {"id": "Q1", "text": "随机种子？", "response": "五个种子。"},
        {"id": "Q2", "text": "数据集？", "response": None},
    ]
    assert sources["R"]["points"] == {"Q1": {"note_id": "reply", "quote": "Five seeds\nwere used."}}


def test_courtesy_comments_are_not_answers():
    notes = [
        post("review", "Reviewer_A", kind="Official_Review", questions="Which datasets?"),
        post("other", "Reviewer_B", kind="Official_Review", questions="Which baselines?"),
        post("a", "Authors", "review", comment="Dear Reviewer,\nThanks for the review.\nAuthors"),
        post("b", "Authors", "other", comment="Thank you!"),
        post("c", "Authors", "other", comment="Many thanks.\nWe included a new baseline."),
    ]
    review, sources, partial = reader.extract(PAPER, FORUM, notes)
    assert partial
    assert sources["A"]["points"] == {}
    assert sources["B"]["points"]["Q1"] == {"note_id": "c", "quote": "We included a new baseline."}
    assert next(r for r in review["reviews"] if r["reviewer"] == "A")["points"][0]["response"] is None
