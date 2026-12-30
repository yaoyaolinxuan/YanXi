"""ESearch/EFetch contract and private-catalog integration, entirely offline."""
import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.library import bibliography, discovery, init_catalog as catalog, paper_store, publication
from backend.library import pubmed_search as search
from backend.library.materials import Problem


PMID = "99000123"
PID = "pubmed:" + PMID
URL = "https://pubmed.ncbi.nlm.nih.gov/" + PMID + "/"


def hits(*ids, total=None, start=0):
    return io.BytesIO(json.dumps({"esearchresult":{"count":str(len(ids) if total is None else total),
                           "retstart":str(start), "idlist":list(ids)}}).encode())


def article(pmid=PMID, doi="10.1234/alpha.2", year="2023", title="Forecasting <i>daily</i> demand",
            kind="Journal Article"):
    return f"""<PubmedArticle><MedlineCitation><PMID Version="1">{pmid}</PMID><Article>
      <Journal><JournalIssue><PubDate><Year>{year}</Year></PubDate></JournalIssue>
      <Title>Illustrative Research</Title></Journal><ArticleTitle>{title}</ArticleTitle>
      <Abstract><AbstractText Label="Aim">Offline <b>example</b>.</AbstractText>
      <AbstractText Label="Result">Strong &amp; stable.</AbstractText></Abstract>
      <AuthorList><Author><LastName>Example</LastName><ForeName>Ada</ForeName></Author>
      <Author><CollectiveName>Data Group</CollectiveName></Author></AuthorList>
      <PublicationTypeList><PublicationType>{kind}</PublicationType></PublicationTypeList></Article>
      </MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType="pubmed">{pmid}</ArticleId>
      <ArticleId IdType="doi">{doi}</ArticleId><ArticleId IdType="pmc">PMC9000123</ArticleId>
      <ArticleId IdType="url">https://example.invalid/not-a-pdf.pdf</ArticleId>
      </ArticleIdList></PubmedData></PubmedArticle>"""


def papers(*xml):
    return io.BytesIO(('<?xml version="1.0"?>\n<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle//EN" '
                       '"https://example.invalid/pubmed.dtd">\n<PubmedArticleSet>' +
                       "".join(xml) + "</PubmedArticleSet>").encode())


@pytest.fixture
def context(tmp_path, monkeypatch):
    from unittest.mock import Mock
    db = tmp_path / "pubmed.sqlite"
    catalog.init_catalog(db)
    paper_store.initialize(db)
    bibliography.initialize(db)
    request, delay = Mock(), Mock()
    monkeypatch.setattr(search, "urlopen", request)
    monkeypatch.setattr(search, "sleep", delay)
    monkeypatch.setattr(search, "_retry_after", 0)
    monkeypatch.setattr(search, "_last_request", None)
    monkeypatch.setattr(search, "_pages", search.OrderedDict())
    monkeypatch.delenv("YANXI_PUBMED_EMAIL", raising=False)
    return db, request, delay


def get(db, q="daily", **options):
    return search.route(db, "POST", ["search"], {}, dict(q=q, **options))[1]


def save(db, pid=PID, **options):
    return search.route(db, "POST", [], {}, dict(id=pid, **options))[1]


def params(request, n, name):
    req = request.call_args_list[n].args[0]
    url = urlsplit(req.full_url)
    assert (url.scheme, url.netloc, url.path) == ("https", "eutils.ncbi.nlm.nih.gov", f"/entrez/eutils/{name}.fcgi")
    assert not url.query and req.get_method() == "POST"
    args = {k:v[0] for k,v in parse_qs(req.data.decode()).items()}
    assert args["db"] == "pubmed" and args["tool"] and "api_key" not in args
    return args


def test_esearch_then_efetch_order_structure_and_rate(context):
    db, request, delay = context
    before = catalog.list_papers(db)
    request.side_effect = [hits(PMID,"42",total=25), papers(article("42",doi=""),article())]
    page = get(db, "time series[tiab] & wind",sort="newest")
    args = params(request,0,"esearch")
    assert args["term"] == "time series[tiab] & wind" and args["sort"] == "pub_date"
    assert "email" not in args
    assert (args["retstart"],args["retmax"],args["retmode"]) == ("0","10","json")
    fetch = params(request,1,"efetch")
    assert fetch["id"] == PMID+",42" and fetch["retmode"] == "xml"
    assert delay.called and delay.call_args.args[0] > .30
    assert page["total"] == 25 and page["has_more"]
    item = page["items"][0]
    assert item["id"] == PID and item["pmid"] == PMID and item["doi"] == "10.1234/alpha.2"
    assert item["source_url"] == URL and item["venue"] == "Illustrative Research"
    assert item["title"] == "Forecasting daily demand" and item["year"] == 2023
    assert item["authors"] == ["Ada Example","Data Group"]
    assert "Aim" in item["abstract"] and "Offline example." in item["abstract"] and "Strong & stable." in item["abstract"]
    assert ".pdf" not in json.dumps(page) and "PMC9000123" in item["pmc_url"]
    assert catalog.list_papers(db) == before


@pytest.mark.parametrize("query", [PMID, "PMID: "+PMID, PMID+"[pmid]", URL])
def test_pmid_scoped_and_cached(context, query):
    db, request, _ = context
    request.side_effect = [hits(PMID), papers(article("9"), article())]
    assert [i["id"] for i in get(db,query)["items"]] == [PID]
    assert params(request,0,"esearch")["term"] == PMID+"[pmid]"
    assert get(db,query,cached_only="1")["items"][0]["source_url"] == URL
    assert request.call_count == 2


def test_page_limits_sort_and_opt_in_contact(context,monkeypatch):
    db, request, _ = context
    monkeypatch.setenv("YANXI_PUBMED_EMAIL","contact@example.invalid")
    request.side_effect = [hits(PMID,total=22000,start=9990), papers(article())]
    page = get(db,page=1000)
    args = params(request,0,"esearch")
    assert args["retstart"] == "9990" and args["sort"] == "relevance"
    assert params(request,1,"efetch")["email"] == args["email"] == "contact@example.invalid"
    assert "contact@" not in str(page)
    assert not page["has_more"] and "10,000" in page["notice"]


@pytest.mark.parametrize("options", [{"q":""},{"q":"https://example.invalid/x"},{"q":"PMID: wrong"},
                                     {"q":"0"},{"page":1001},{"page":0},{"page":2,"q":PMID},
                                     {"sort":"unknown"},{"q":"x"*301}])
def test_invalid_input_does_not_call_provider(context,options):
    db, request, _ = context
    with pytest.raises(Problem) as error:
        get(db,**options)
    assert error.value.status == 422 and not request.called


def test_no_result_is_not_an_outage(context):
    db, request, _ = context
    request.side_effect = [hits()]
    page = get(db)
    assert page["total"] == 0 and page["items"] == [] and request.call_count == 1


@pytest.mark.parametrize("failure,code", [(TimeoutError(),"pubmed_timeout"),
                       (URLError(TimeoutError()),"pubmed_timeout"),(URLError("offline"),"pubmed_offline"),
                       (HTTPError(URL,429,"limit",{"Retry-After":"30"},None),"pubmed_limited"),
                       (HTTPError(URL,503,"down",{},None),"pubmed_unavailable"),
                       (b"not json","pubmed_invalid"),(b'{"error":"API rate limit exceeded"}',"pubmed_limited")])
def test_distinct_outages(context,failure,code):
    db, request, _ = context
    request.side_effect = [io.BytesIO(failure) if isinstance(failure,bytes) else failure]
    with pytest.raises(Problem) as error:
        get(db)
    assert error.value.code == code
    if code == "pubmed_limited":
        with pytest.raises(Problem) as again:
            get(db,"another term")
        assert again.value.status == 429 and request.call_count == 1


def test_matching_pmid_required_and_missing_fields_visible(context):
    db, request, _ = context
    sparse = """<PubmedArticle><MedlineCitation><PMID>15</PMID>
        <Article><VernacularTitle>Local title</VernacularTitle></Article></MedlineCitation></PubmedArticle>"""
    request.side_effect = [hits("15",PMID,"16"),papers(sparse, article(title=""), article("13"))]
    page = get(db)
    assert page["notice"] and {i["id"] for i in page["items"]} == {"pubmed:15",PID,"pubmed:16"}
    item = page["items"][0]
    assert not item["year"] and not item["abstract"] and not item["authors"]
    assert save(db,"pubmed:15")["year"] is None
    for pid in (PID,"pubmed:16","pubmed:13"):
        with pytest.raises(Problem):
            save(db,pid)
    request.side_effect = [hits("13")]
    with pytest.raises(Problem):
        get(db,PMID)


def test_confirmed_doi_and_pmid_save_idempotency(context):
    db, request, _ = context
    before = len(catalog.list_papers(db))
    request.side_effect = [hits(PMID),papers(article())]
    get(db)
    for key in ("title","source_url","doi","filename"):
        with pytest.raises(Problem):
            save(db,**{key:"replacement"})
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _:save(db),range(3)))
    assert all(p["id"] == PID for p in results)
    assert sorted(p["save_status"] for p in results) == ["created","existing","existing"]
    assert len(catalog.list_papers(db)) == before+1
    assert catalog.get_paper(db,PID)["pubmed"]["source_url"] == URL
    assert "Offline example" in catalog.get_paper(db,PID)["pubmed"]["abstract"]
    assert not paper_store.has_fulltext(db,PID)
    row = get(db)["items"][0]
    assert row["personal_id"] == PID and not row["has_fulltext"] and row["status"] == "unread"
    papers_all = publication.enrich(db,discovery.list_all(db))
    found = publication.filter_papers(papers_all,dict(source="pubmed",publication_type="article",year_from=2023,venue="illustrative"))
    assert [r["id"] for r in found] == [PID]
    bib = bibliography.route(db,"GET",[PID],None)[1]
    assert bib["entry"]["authors"] == row["authors"] and bib["sources"]["authors"] == "pubmed"
    assert bib["entry"]["type"] == "article" and bib["entry"]["doi"] == row["doi"]
    assert catalog.list_papers(db,query="PMID: "+PMID)[0]["id"] == PID
    catalog.set_paper_status(db,PID,"deep_read")
    assert save(db)["status"] == "deep_read"
    catalog.set_trashed(db,PID,True)
    assert get(db)["items"][0]["in_trash"]
    with pytest.raises(Problem) as blocked:
        save(db)
    assert (blocked.value.status, blocked.value.code) == (409, "in_trash")
    assert catalog.get_paper(db,PID)["is_trashed"]
    restored = save(db,restore=True)
    assert restored["status"] == "deep_read" and restored["save_status"] == "restored"
    assert save(db,restore=True)["save_status"] == "existing"
    assert not catalog.get_paper(db,PID)["is_trashed"] and request.call_count == 2


def test_existing_doi_preserves_user_edits_and_same_title_is_not_an_id(context):
    db, request, _ = context
    pid = "arxiv:2601.99111"
    discovery.add_paper(db,dict(id=pid,arxiv_id=pid[6:],title="Forecasting daily demand",
                         year=2025,venue="arXiv",doi="https://doi.org/10.1234/ALPHA.2",
                         abstract="preserve this",authors=["Existing author"]),match_title=False)
    catalog.set_paper_status(db,pid,"skimmed")
    before = catalog.get_paper(db,pid)
    request.side_effect = [hits(PMID,"19"),papers(article(),article("19",doi="10.5555/different"))]
    a,b = get(db)["items"]
    assert a["personal_id"] == pid and not b["personal_id"]
    duplicate = save(db)
    assert duplicate["id"] == pid and duplicate["save_status"] == "existing"
    assert save(db,"pubmed:19")["id"] == "pubmed:19"
    assert catalog.get_paper(db,pid) == before
    with closing(catalog._connect(db)) as conn:
        assert conn.execute("SELECT abstract FROM paper_discovery WHERE paper_id=?",(pid,)).fetchone()[0] == "preserve this"
        assert not conn.execute("SELECT 1 FROM papers WHERE id=?", (PID,)).fetchone()


def test_strict_source_and_corrected_doi(context):
    db, request, _ = context
    pid = "arxiv:2601.99112"
    discovery.add_paper(db,dict(id=pid,arxiv_id=pid[6:],title="Manually corrected",year=2025,venue="arXiv"))
    bibliography.route(db,"PATCH",[pid],{"doi":"10.1234/alpha.2"})
    request.side_effect = [hits(PMID),papers(article())]
    assert get(db)["items"][0]["personal_id"] == pid and save(db)["id"] == pid


def test_cache_scope_expiry_and_offline_local_only(context,tmp_path):
    db, request, _ = context
    request.side_effect = [hits(PMID),papers(article())]
    get(db)
    save(db)
    with pytest.raises(Problem):
        save(tmp_path / "separate.sqlite")
    search._pages.clear()
    with pytest.raises(Problem):
        get(db,cached_only="1")
    with pytest.raises(Problem):
        save(db)
    request.side_effect = URLError("offline")
    local = get(db)
    assert local["source"] == "local" and "本地" in local["notice"] and "离线" in local["notice"]
    assert local["items"][0]["personal_id"] == PID
    catalog.set_trashed(db,PID,True)
    with pytest.raises(Problem):
        get(db,PMID)


def test_year_text_and_preprint(context):
    db, request, _ = context
    xml = article(kind="Preprint").replace("<Year>2023</Year>","<MedlineDate>2020 Nov-2021 Jan</MedlineDate>")
    request.side_effect = [hits(PMID),papers(xml)]
    assert get(db)["items"][0]["year"] == 2020
    save(db)
    assert publication.enrich(db,[catalog.get_paper(db,PID)])[0]["publication_type"] == "preprint"


def test_duplicate_and_conflicting_identifiers_never_overwrite_or_restore(context):
    db, request, _ = context
    for aid in ("2601.99001", "2601.99002"):
        catalog.upsert_paper(db, dict(arxiv_id=aid, short_name=aid, title=aid, year=2025,
                                     venue="arXiv", doi="10.1234/alpha.2"))
    catalog.set_trashed(db,"arxiv:2601.99002",True)
    request.side_effect = [hits(PMID),papers(article())]
    assert get(db)["items"][0]["ambiguous"]
    for restore in [True,False]:
        with pytest.raises(Problem) as error:
            save(db,restore=restore)
        assert error.value.code == "ambiguous_result"
    assert catalog.get_paper(db,"arxiv:2601.99002")["is_trashed"]
    bibliography.route(db,"PATCH",["arxiv:2601.99002"],{"doi":""})
    assert save(db)["id"] == "arxiv:2601.99001"
    assert catalog.get_paper(db,"arxiv:2601.99002")["is_trashed"]


def test_identifier_not_title_and_verified_openalex_only(context):
    db, request, _ = context
    pid = discovery.add_paper(db, dict(id="openalex:W99999999991", openalex_id="W99999999991",
        title="Forecasting daily demand", year=2021, venue="Example", cited_by_count=1))["id"]
    with closing(catalog._connect(db)) as conn, conn:
        conn.execute("UPDATE paper_openalex SET doi=? WHERE paper_id=?",("10.1234/alpha.2",pid))
    request.side_effect = [hits(PMID),papers(article())]
    assert get(db)["items"][0]["personal_id"] == pid
    with closing(catalog._connect(db)) as conn, conn:
        conn.execute("UPDATE paper_openalex SET matches_catalog=0 WHERE paper_id=?",(pid,))
    assert get(db)["items"][0]["personal_id"] is None
    assert not save(db)["has_fulltext"]


def test_authors_source_and_user_edits(context):
    db, request, _ = context
    request.side_effect = [hits(PMID),papers(article())]
    get(db)
    save(db)
    assert catalog.get_paper(db,PID)["pubmed"]["authors"] == ["Ada Example","Data Group"]
    with closing(catalog._connect(db)) as conn, conn:
        conn.execute("UPDATE paper_discovery SET source_url=? WHERE paper_id=?",
                     ("https://pubmed.ncbi.nlm.nih.gov/42/",PID))
    assert "pubmed" not in catalog.get_paper(db,PID)
    assert not bibliography.route(db,"GET",[PID],None)[1]["entry"]["authors"]
    with closing(catalog._connect(db)) as conn, conn:
        conn.execute("UPDATE paper_discovery SET source_url=? WHERE paper_id=?",(URL,PID))
    changes = {"authors":["Edited author"],"type":"misc","venue":"Checked source","year":2024}
    bibliography.route(db,"PATCH",[PID],changes)
    save(db)
    entry = bibliography.route(db,"GET",[PID],None)[1]["entry"]
    for key, value in changes.items():
        assert entry[key] == value
    assert publication.enrich(db,[catalog.get_paper(db,PID)])[0]["publication_type"] == "misc"


def test_book_and_unconfirmed_locations(context):
    db, request, _ = context
    book = """<PubmedBookArticle><BookDocument><PMID>14</PMID><ArticleIdList>
        <ArticleId IdType="doi">not a doi</ArticleId></ArticleIdList>
        <Book><BookTitle>Collected Cases</BookTitle><PubDate><Year>1998</Year></PubDate></Book>
        <ArticleTitle>A chapter</ArticleTitle></BookDocument></PubmedBookArticle>"""
    alternate = article(doi="").replace("<ArticleTitle>",
        '<ELocationID EIdType="doi">10.9876/verified</ELocationID><ArticleTitle>')
    alternate = alternate.replace("<Title>Illustrative Research</Title>","<ISOAbbreviation>J Test</ISOAbbreviation>")
    alternate = alternate.replace("PMC9000123","other.example")
    request.side_effect = [hits("14",PMID),papers(book,alternate)]
    a,b = get(db)["items"]
    assert (a["title"],a["venue"],a["year"],a["doi"]) == ("A chapter","Collected Cases",1998,None)
    assert (b["doi"],b["venue"],b["pmc_url"]) == ("10.9876/verified","J Test",None)
    save(db,"pubmed:14")
    assert publication.enrich(db,[catalog.get_paper(db,"pubmed:14")])[0]["publication_type"] == "book"


@pytest.mark.parametrize("content", [b"<invalid>",b"<PubmedArticleSet><ERROR>Not available</ERROR></PubmedArticleSet>",
                                    b"<PubmedArticleSet>"+b" "*4_194_304+b"</PubmedArticleSet>"])
def test_invalid_fetch_response_is_not_empty_results(context,content):
    db, request, _ = context
    request.side_effect = [hits(PMID),io.BytesIO(content)]
    with pytest.raises(Problem) as error:
        get(db)
    assert error.value.code == "pubmed_invalid"
    with pytest.raises(Problem):
        save(db)


def test_cache_rechecks_in_parallel_and_expires(context,monkeypatch):
    db, request, _ = context
    request.side_effect = [hits(PMID),papers(article())]
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(p["items"][0]["id"] == PID for p in pool.map(lambda _:get(db),range(4)))
    assert request.call_count == 2
    later = search.monotonic()+901
    monkeypatch.setattr(search,"monotonic",lambda:later)
    with pytest.raises(Problem):
        save(db)
    with pytest.raises(Problem):
        get(db,cached_only="1")
    assert request.call_count == 2
