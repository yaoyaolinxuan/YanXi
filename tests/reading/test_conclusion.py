"""Conservative block-level boundaries, including weak structure and running headers."""
import pytest

from backend.reading.segment import deferred_sections


def heading(n, title, page=2, **extra):
    return {"id": f"p{page}-b{n}", "kind": "title", "en": title, "page": page, **extra}


def text(n, value, page=2):
    return {**heading(n, value, page), "kind": "text"}


@pytest.mark.parametrize("label, child, peer", [
    ("6 Conclusion", "6.1 Future Work", "7 Ethical considerations"),
    ("6. Conclusions and Future Work", "6.1 Further questions", "7. Acknowledgments"),
    ("VI. CONCLUSIONS", "A. Future Work", "VII. Disclosure"),
    ("六、结论与展望", "未来研究", "七、致谢"),
    ("第六章 结论和未来工作", "6.1 局限性", "第七章 研究声明"),
    ("4.2 Conclusion", "4.2.1 Limitations", "5 Impact"),
    ("Conclusion & Future Work", "Future Work", "Acknowledgements"),
    ("Concluding remarks", "Limitations", "Funding"),
    ("Conclusions", "Discussion", "Data Availability Statement"),
    ("结论与展望", "后续工作", "致谢"),
])
def test_peer_after_complete_conclusion(label, child, peer):
    rows = [heading(1, label), text(2, "Results."), heading(3, child), text(4, "Continued"),
            text(1, "on the next page.", 3), heading(2, peer, 3), text(3, "Tail body", 3),
            heading(4, "References", 3), text(5, "[1] Source.", 3), heading(1, "Appendix", 4)]
    assert deferred_sections(rows) == [
        {"kind": "after_conclusion", "start_id": "p3-b2", "end_id": "p3-b3"},
        {"kind": "references", "start_id": "p3-b4", "end_id": "p3-b5"},
        {"kind": "appendix", "start_id": "p4-b1", "end_id": "p4-b1"}]


def test_known_subheadings_and_uncertain_structure_do_not_cut_off_the_discussion():
    rows = [heading(1, "6 Conclusion"), heading(2, "6.1 Acknowledgments"), text(3, "More to say."),
            heading(4, "6.2 References"), heading(5, "6.3 Appendix"), heading(6, "Future directions"),
            text(7, "7 papers discuss future work."), heading(8, "3 Old heading"),
            text(9, "Results are not yet complete."), heading(10, "References")]
    assert deferred_sections(rows) == [{"kind": "references", "start_id": "p2-b10", "end_id": "p2-b10"}]


def test_reliable_heading_levels_and_separate_peer_ranges():
    rows = [heading(1, "Conclusions", level=2), heading(2, "Funding", level=3),
            text(3, "Still part of the conclusion."), heading(4, "Ethics", level=2),
            heading(5, "Impact on policy", level=3), text(6, "Two sentences."),
            heading(7, "Acknowledgments", level=1), text(8, "Thanks.")]
    assert deferred_sections(rows) == [
        {"kind": "after_conclusion", "start_id": "p2-b4", "end_id": "p2-b6"},
        {"kind": "after_conclusion", "start_id": "p2-b7", "end_id": "p2-b8"}]


def test_weak_evidence_is_not_a_cut_even_when_a_title_follows():
    for candidate in (text(1, "In conclusion, we show the task."), heading(1, "Conclusion .... 5"),
                      {**heading(1, "Conclusion"), "kind": "figure"},
                      {**heading(1, "Conclusion"), "kind": "header_footer"},
                      heading(1, "Conclusion", bbox=[40, 3, 100, 20])):
        assert not deferred_sections([candidate, heading(2, "7 Funding"), text(3, "Further work")])
    assert not deferred_sections([heading(1, "Conclusion"), heading(2, "More ideas"),
                                  text(3, "This is a subsection."), text(4, "The end.")])
    assert not deferred_sections([heading(1, "6 Conclusions"), text(2, "To be continued"),
                                  heading(1, "6 Conclusions", page=3, bbox=[40, 4, 100, 23]),
                                  text(2, "continued on this page", 3)])


def test_contents_and_running_headers_cannot_start_a_deferred_range():
    rows = [heading(1, "Contents", 1), heading(2, "5 Conclusion", 1), heading(3, "6 Funding", 1),
            heading(4, "References", 1), heading(5, "Appendix", 1), heading(1, "1 Introduction"),
            text(2, "See the Conclusion below."), heading(3, "5 Conclusion"),
            heading(1, "References", page=3, bbox=[42, 5, 96, 20]), text(2, "The final sentence.", 3),
            heading(3, "References", 3)]
    assert deferred_sections(rows) == [{"kind": "references", "start_id": "p3-b3", "end_id": "p3-b3"}]


def test_missing_conclusion_keeps_arbitrary_sections_and_uses_existing_fallback():
    rows = [heading(1, "5 Experiments"), heading(2, "6 Funding"), text(3, "Experiments continue."),
            heading(4, "Supplementary Material"), text(5, "Extra results")]
    assert deferred_sections(rows) == [{"kind": "appendix", "start_id": "p2-b4", "end_id": "p2-b5"}]


def test_repeated_identical_page_headers_are_not_boundaries():
    rows = [heading(1, "5 Conclusion"), text(2, "Continued below."),
            heading(1, "Funding", 3, bbox=[61, 28, 120, 42]), text(2, "Conclusion continues.", 3),
            heading(1, "Funding", 4, bbox=[61, 28, 120, 42]), text(2, "Last paragraph.", 4)]
    assert deferred_sections(rows) == []


def test_an_inner_conclusion_does_not_replace_its_parent():
    rows = [heading(1, "6 Conclusion"), heading(2, "6.1 Conclusion"), heading(3, "6.2 Future Work"),
            text(4, "Final thought."), heading(5, "7 Acknowledgments")]
    assert deferred_sections(rows) == [{"kind":"after_conclusion", "start_id":"p2-b5", "end_id":"p2-b5"}]


@pytest.mark.parametrize("labels", [
    ["2.3 Conclusion", "3 Experiments", "4 Discussion", "5 Conclusion", "6 Acknowledgments"],
    ["2.1 Conclusions", "2.2 Experiment", "2.3 Findings", "2.4 Conclusion and Future Work", "3 Funding"],
    ["第三节 结论", "第四节 试验", "第三章 结果", "第四章 结论与展望", "第五章 研究声明"],
    ["Conclusion", "Funding", "Discussion", "Conclusions", "Acknowledgements"],
])
def test_later_conclusion_keeps_intervening_research(labels):
    rows = [heading(i, label) for i, label in enumerate(labels, 1)]
    rows.insert(-1,text(6,"Last paragraph of the real conclusion."))
    rows.extend([heading(7,"References"),heading(8,"Appendix"),heading(9,"Conclusion")])
    assert deferred_sections(rows) == [
        {"kind":"after_conclusion", "start_id":"p2-b5", "end_id":"p2-b5"},
        {"kind":"references", "start_id":"p2-b7", "end_id":"p2-b7"},
        {"kind":"appendix", "start_id":"p2-b8", "end_id":"p2-b9"}]


@pytest.mark.parametrize("title,children,peer", [
    ("VI. Conclusion", ["A. Findings", "B. Scope", "C. Future Work", "D. Further observations",
                        "I. Limitations", "V. Methods"], "VII. Ethics"),
    ("第六章 结论与展望", ["第一节 主要发现", "一、局限", "第二节 展望"], "第七章 附表"),
    ("六、结论", ["二、其他讨论", "3 Follow up"], "七、研究声明"),
    ("Conclusion", ["6.1 Future plans", "6.2 Acknowledgments", "6.3 References"], "Funding"),
    ("6 Conclusion", ["I. Outlook", "C. Prospects", "6.1 Findings"], "7 Ethics"),
])
def test_mixed_or_missing_hierarchy_keeps_subsections(title, children, peer):
    rows = [heading(i, label) for i, label in enumerate([title, *children, peer], 1)]
    assert deferred_sections(rows) == [
        {"kind": "after_conclusion", "start_id": rows[-1]["id"], "end_id": rows[-1]["id"]}]


def test_continued_table_of_contents_never_hides_the_body():
    rows = [heading(1, "Contents", 1), heading(2, "1 Introduction", 1),
            heading(1, "6 Conclusion"), heading(2, "7 Acknowledgments"), heading(3, "References"),
            heading(1, "1 Introduction", 3), text(2, "Our method", 3),
            heading(1, "6 Conclusion", 4), heading(2, "7 Acknowledgments", 4)]
    assert deferred_sections(rows) == [{"kind":"after_conclusion", "start_id":"p4-b2", "end_id":"p4-b2"}]
