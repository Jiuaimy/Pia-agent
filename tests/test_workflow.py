import json
import time

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from pia import app, discovery, easyscholar, library, publications, rankings, research, sources, store


@pytest.fixture(autouse=True)
def offline_venue_lookup(monkeypatch):
    monkeypatch.delenv("EASYSCHOLAR_API_KEY", raising=False)


def make_pdf(title):
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((45, 55), f"{title}\n\n1 Introduction\n\n"
                         "We study local differential privacy for trajectory synthesis.")
        page = document.new_page()
        page.insert_text((45, 55), "2 Privacy Analysis\n\n"
                         "Theorem 1. The mechanism satisfies local differential privacy.\n\n"
                         "The experiment compares our method with an existing baseline.")
        document.set_metadata({"title": title})
        return document.tobytes()


def test_report_provenance_and_checkpoint_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(research, "DATA", tmp_path)
    real_analyze = research.analyze

    def analyze(state):
        if not errors:
            errors.append("simulated interruption")
            raise RuntimeError(errors[-1])
        return real_analyze(state)

    errors = []
    monkeypatch.setattr(research, "analyze", analyze)
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        pdf = make_pdf("Trajectory Privacy Study")
        paper_id = client.post("/api/papers/upload", files={
            "file": ("test.pdf", pdf, "application/pdf"),
        }).json()["id"]
        duplicate = client.post("/api/papers/upload", files={"file": ("duplicate.pdf", pdf)})
        assert duplicate.json()["id"] == paper_id
        job = client.post("/api/jobs", json={
            "topic": "What privacy guarantee does the method provide?",
            "paper_ids": [paper_id],
        }).json()
        job_url = f"/api/jobs/{job['id']}"
        first = client.get(job_url).json()
        assert first["status"] == "failed"
        assert client.post(job_url + "/resume").status_code == 202
        complete = client.get(job_url).json()
        assert complete["status"] == "complete"
        assert sum(event["stage"] == "read" and event["status"] == "complete"
                   for event in complete["events"]) == 1
        privacy = next(row for row in complete["result"]["matrix"] if row["dimension"] == "隐私与理论")
        ref = privacy["cells"][0]["reference"]
        assert ref["page"] == 2
        assert ref["quote"] in client.get(f"/api/evidence/{ref['id']}").json()["text"]
        assert client.get(f"/api/papers/{paper_id}/pdf").content == pdf
        markdown = client.get(job_url + "/report.md").text
        assert f"/api/papers/{paper_id}/pdf#page=2" in markdown
        assert markdown.startswith("# ") and "\n## 参考文献\n" in markdown
        assert research.checked_reference(ref["id"], "Fabricated quote that is not in the PDF.", {ref["id"]}) is None
        assert research.checked_reference(ref["id"], ref["quote"], set()) is None
        answer = client.post("/api/ask", json={
            "question": "local differential privacy", "paper_ids": [paper_id],
        }).json()
        assert answer["mode"] == "extractive"
        assert all(item["paper_id"] == paper_id for item in answer["references"])


def test_doi_mismatch_rejected_before_insert(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(library, "resolve_doi", lambda _: {"title": "Different Title"})
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        response = client.post(
            "/api/papers/upload", data={"doi": "10.1234/sample"},
            files={"file": ("test.pdf", make_pdf("Uploaded Paper"))},
        )
        assert response.status_code == 422
        assert client.get("/api/papers").json() == []


def test_discovery_keeps_year_filters_when_crossref_is_needed(monkeypatch):
    def get_json(url, **params):
        if url.startswith("https://api.openalex.org"):
            assert params["filter"] == "from_publication_date:2023-01-01,to_publication_date:2024-12-31"
            raise httpx.ConnectError("simulated outage")
        assert params["filter"] == "from-pub-date:2023-01-01,until-pub-date:2024-12-31"
        return {"message": {"items": [
            {"DOI": "10.1234/abc", "title": ["Paper"], "issued": {"date-parts": [[2023]]}},
            {"DOI": "10.1234/abc", "title": ["Paper"], "issued": {"date-parts": [[2023]]}},
        ]}}

    monkeypatch.setattr(sources, "get_json", get_json)
    results = sources.discover("trajectory privacy", 2023, 2024)
    assert len(results) == 1
    assert results[0]["source"] == "Crossref"
    assert results[0]["year"] == 2023


def test_trajectory_query_expansion_filters_and_sorts_shared_candidates(monkeypatch):
    calls = []

    def record(title, year, citations, identifier=None):
        return {
            "title": title, "doi": None, "year": year, "citations": citations,
            "authors": ["Alice Author"], "index_id": title,
            "arxiv_id": identifier, "pdf_url": None, "source": "OpenAlex",
        }

    def index_search(query, since, until, page):
        assert page == 1
        calls.append(query)
        general = record("Private Trajectory Publication", 2022, 40)
        if "publishing" in query:
            return [
                general,
                record("Genomic Data Publishing", 2025, 100),
                record("Trajectory Release With Unknown Date", None, 110),
            ], "OpenAlex", 3, False
        return [
            record("Differentially Private Trajectory Synthesis", 2025, 2, "2408.12842"),
            general,
            record("Historical Trajectory Study", 1990, 500),
        ], "OpenAlex", 3, False

    monkeypatch.setattr(sources, "index_search", index_search)
    results = sources.discover("轨迹发布", 2020, 2026, order="year")
    assert calls == sources.discovery_queries("轨迹发布")
    assert [result["year"] for result in results] == [2025, 2022]
    assert results[1]["matched_queries"] == calls
    assert sources.sort_candidates(results, "fulltext")[0]["arxiv_id"] == "2408.12842"
    assert sources.sort_candidates(results, "citations")[0]["citations"] == 40


def test_google_scholar_source_contract_and_missing_key(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)

    def get_json(url, **params):
        assert url == "https://serpapi.com/search.json"
        assert (params["engine"], params["q"], params["as_ylo"], params["as_yhi"], params["start"]) == (
            "google_scholar", "Private trajectories", 2022, 2024, 20,
        )
        return {
            "search_metadata": {"status": "Success"},
            "organic_results": [
                {"title": "Recent result", "publication_info": {"summary": "A Author - A Venue, 2024 - publisher.org"}},
                {
                    "title": "Highly cited result",
                    "link": "https://doi.org/10.48550/arxiv.2302.06180",
                    "publication_info": {"summary": "B Author - A Venue, 2023 - publisher.org"},
                    "inline_links": {"cited_by": {"total": 52}},
                    "resources": [
                        {"file_format": "PDF", "link": "javascript:invalid"},
                        {"file_format": "PDF", "link": "https://arxiv.org/pdf/2302.06180v1"},
                    ],
                },
            ],
        }

    monkeypatch.setattr(sources, "get_json", get_json)
    params = {"q": "Private trajectories", "source": "scholar", "since": 2022, "until": 2024,
              "sort": "citations", "page": 2}
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/discover/pages", params=params).status_code == 422
        monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
        response = client.get("/api/discover/pages", params=params)
        assert response.status_code == 200
        assert client.get("/api/status").json()["scholar_enabled"] is True
        first, second = response.json()["items"]
        assert first["source"] == "Google Scholar"
        assert first["citations"] == 52 and first["year"] == 2023
        assert first["arxiv_id"] == "2302.06180"
        assert first["pdf_url"] == "https://arxiv.org/pdf/2302.06180v1"
        assert second["citations"] is None


def test_paging_preserves_both_queries_and_matches_verified_venue_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    (tmp_path / "venue-rankings.csv").write_text(
        "system,venue,issn,rank,year,category,url\n"
        "CAS,,1556-6021,1区,2025,计算机科学（大类）,https://www.fenqubiao.com/\n",
        encoding="utf-8",
    )
    calls = []

    def index_search(query, since, until, page, index=None):
        calls.append((query, page, index))
        return [
            {"title": "Trajectory publication example", "doi": None, "year": 2024,
             "venue": "IEEE Transactions on Information Forensics and Security",
             "venue_kind": "journal", "issns": ["1556-6013", "1556-6021"],
             "arxiv_id": None, "source": "OpenAlex", "publication_status": "verified",
             "identity_title": "trajectory publication example", "merge_keys": ["ex:1"]},
            {"title": "Trajectory publication companion", "doi": None, "year": 2024,
             "venue": "Genetic and Evolutionary Computation Conference Companion",
             "venue_kind": "conference", "arxiv_id": None, "source": "OpenAlex",
             "publication_status": "verified", "identity_title": "trajectory publication companion",
             "merge_keys": ["ex:2"]},
        ], "OpenAlex", 84, page == 1

    monkeypatch.setattr(sources, "index_search", index_search)
    monkeypatch.setattr(research, "DATA", tmp_path)
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        first = client.get("/api/discover/pages", params={"q": "轨迹发布"}).json()
        second = client.get("/api/discover/pages", params=[
            ("q", "轨迹发布"), ("page", first["next_page"]), ("index", "Crossref"), ("index", "OpenAlex"),
        ]).json()
    assert len(calls) == 4 and [call[1:] for call in calls[2:]] == [(2, "Crossref"), (2, "OpenAlex")]
    assert first["upstream_counts"][0]["total"] == 84
    assert second["next_page"] is None
    assert second["items"][0]["relevance_rank"] > first["items"][1]["relevance_rank"]
    assert [(entry["system"], entry["rank"], entry["year"]) for entry in first["items"][0]["rankings"]] == [
        ("CCF", "A", 2026), ("JCR", "Q1", 2025), ("CAS", "1区", 2025),
    ]
    assert first["items"][1]["rankings"] == []


def test_easyscholar_updates_are_shared_and_preserve_local_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setenv("EASYSCHOLAR_API_KEY", "test-key")
    queued = []
    monkeypatch.setattr(easyscholar.EXECUTOR, "submit", lambda *args: queued.append(args))

    venue = "IEEE Transactions on Information Forensics and Security"
    items = [
        {"title": "One paper", "doi": None, "year": 2025, "venue": venue,
         "venue_kind": "journal", "arxiv_id": None, "source": "OpenAlex", "rankings": [], "publication_status": "verified"},
        {"title": "Another paper", "doi": None, "year": 2024, "venue": venue,
         "venue_kind": "journal", "arxiv_id": None, "source": "OpenAlex", "rankings": [], "publication_status": "verified"},
    ]

    def get(url, **kwargs):
        assert url == easyscholar.API_URL
        assert kwargs["params"] == {"secretKey": "test-key", "publicationName": venue}
        return httpx.Response(200, request=httpx.Request("GET", url), json={
            "code": 200, "data": {"officialRank": {"all": {
                "ccf": "B", "sci": "Q2", "sciBase": "工程技术2区",
                "sciUp": "计算机科学1区", "sciif": "8.7",
            }}},
        })

    monkeypatch.setattr(easyscholar.httpx, "get", get)
    monkeypatch.setattr(app, "discover_page", lambda *_: {"items": [item.copy() for item in items]})
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        first = client.get("/api/discover/pages", params={"q": "TIFS"}).json()["items"]
        second = client.get("/api/discover/pages", params={"q": "TIFS"}).json()["items"]
        key = first[0]["easy_scholar"]["key"]
        assert all(item["easy_scholar"]["key"] == key for item in first + second)
        assert len(queued) == 1
        pending = client.get("/api/venue-rankings", params={"key": key}).json()[key]
        assert pending["status"] == "pending"
        callback, *args = queued.pop()
        callback(*args)
        updated = client.get("/api/venue-rankings", params={"key": key}).json()[key]
        assert updated["status"] == "ready" and all(rank["year"] is None for rank in updated["rankings"])
        assert [rank["category"] for rank in updated["rankings"] if rank["system"] == "CAS"] == [
            "升级版 · 计算机科学",
        ]
        assert any(rank["system"] == "IF" and rank["rank"] == "8.7" for rank in updated["rankings"])
        legacy_rank = {
            "system": "CAS", "rank": "2区", "category": "基础版 · 工程技术", "year": None,
            "url": easyscholar.SOURCE,
        }
        old_rankings = [*updated["rankings"], legacy_rank]
        with store.database() as conn:
            conn.execute("UPDATE easy_scholar_cache SET rankings=? WHERE cache_key=?", (json.dumps(old_rankings), key))
        assert client.get("/api/venue-rankings", params={"key": key}).json()[key]["rankings"] == updated["rankings"]
        cached = client.get("/api/discover/pages", params={"q": "TIFS"}).json()["items"]
        assert cached[0]["easy_scholar"]["status"] == "ready" and not queued
        assert cached[0]["easy_scholar"]["rankings"] == updated["rankings"]
        cached[0]["rankings"] = [{"system": "CCF", "rank": "A", "year": 2026}]
        assert [row["rank"] for row in easyscholar.combined_rankings(cached[0]) if row["system"] == "CCF"] == ["A"]

        prior_candidate = {
            **items[0], "venue": "Verified test journal", "issns": [], "rankings": [legacy_rank],
            "easy_scholar": {"key": key, "status": "ready", "rankings": old_rankings},
        }
        monkeypatch.delenv("EASYSCHOLAR_API_KEY")
        monkeypatch.setattr(app, "get_job", lambda _: {"result": {
            "topic": "Report from before the change", "candidates": [prior_candidate],
            "papers": [], "coverage": [], "plan": {"queries": []}, "review": {"located": 0}, "summary": [],
        }})
        result = client.get("/api/jobs/" + "a" * 32 + "/report.md")
        assert result.status_code == 200
        assert "[中科院计算机科学 1 区]" in result.text
        assert "升级版" not in result.text and "基础版" not in result.text


def test_repository_copy_is_not_the_publication_and_privtrace_uses_proceedings():
    repository = {
        "landing_page_url": "https://doi.org/10.22028/d291-47504",
        "source": {"type": "repository", "display_name": "Publications of the UdS (Saarland University)"},
    }
    item = {
        "id": "https://openalex.org/W7155095328",
        "doi": "https://doi.org/10.22028/d291-47504",
        "type": "other", "display_name": sources.PRIVTRACE_PUBLICATION["title"],
        "publication_year": 2023, "cited_by_count": 31, "primary_location": repository,
    }
    result = sources.openalex_record(item)
    assert result["venue_kind"] == "repository" and not result["venue"] and result["doi"] is None
    assert result["repository_doi"] == "10.22028/d291-47504"
    assert sources.correct_publication(result)
    assert result["venue"] == "USENIX Security Symposium"
    assert result["authors"][1] == "Zhikun Zhang" and len(result["authors"]) == 7
    assert result["url"] == sources.PRIVTRACE_PUBLICATION["url"] and result["citations"] is None
    publications.verify_publications([result])
    rankings.annotate_rankings([result])
    assert [(entry["system"], entry["rank"]) for entry in result["rankings"]] == [("CCF", "A")]

    formal = {
        "landing_page_url": "https://doi.org/10.1234/formal",
        "source": {"type": "journal", "display_name": "Formal Journal"},
        "version": "publishedVersion",
    }
    separate_paper = {**item, "display_name": "Separate paper", "locations": [repository, formal]}
    verified = sources.openalex_record(separate_paper)
    assert verified["doi"] == "10.1234/formal" and verified["venue"] == "Formal Journal"
    assert verified["repository_doi"] == "10.22028/d291-47504"

    unresolved = sources.openalex_record({**separate_paper, "locations": [repository]})
    sources.merge_publication(unresolved, verified)
    assert unresolved["venue"] == "Formal Journal" and unresolved["doi"] == "10.1234/formal"


def test_discovery_uses_registered_metadata_and_quarantines_conflicts(monkeypatch):
    title = "A repeatable trajectory privacy study"
    remote = {}
    for number, first in (("first", "Alice"), ("second", "Bob")):
        doi = f"10.1234/{number}"
        remote[doi] = sources.crossref_record({
            "DOI": doi, "title": [title], "issued": {"date-parts": [[2025]]},
            "author": [{"given": first, "family": "Chen"}, {"given": "Gina", "family": "Lee"}],
            "type": "journal-article", "container-title": ["IEEE Transactions on Knowledge and Data Engineering"],
            "ISSN": ["1041-4347"],
        })

    def candidate(number, name, candidate_title=title, index=None):
        return {
            "title": candidate_title, "authors": [name], "doi": f"10.1234/{number}" if number else None,
            "venue": "Only an index hint", "venue_kind": "journal", "source": "OpenAlex", "year": 2024,
            "arxiv_id": "2302.06180", "pdf_url": "https://example.org/paper.pdf", "index_id": index,
            "index_url": f"https://openalex.org/{index}",
        }

    rows = [
        candidate("first", "Chen, Alice", index="W1"), candidate("second", "Bob Chen", index="W2"),
        candidate("first", "Unrelated Author", candidate_title="Wrong DOI linked by index", index="W3"),
        candidate(None, "Unrelated Author", index="W4"),
    ]
    monkeypatch.setattr(sources, "index_search", lambda *_: (rows, "OpenAlex", 4, False))
    monkeypatch.setattr(publications, "crossref_records", lambda dois, _: {doi: remote[doi] for doi in dois})
    result = sources.discover("privacy")
    assert len(result) == 4
    assert [row["publication_status"] for row in result] == ["verified", "verified", "conflict", "unverified"]
    assert result[0]["year"] == 2025 and result[0]["authors"] == ["Alice Chen", "Gina Lee"]
    assert result[0]["venue"] == "IEEE Transactions on Knowledge and Data Engineering"
    assert result[0]["rankings"] and result[1]["rankings"]
    for row in result[2:]:
        assert row["venue"] == "" and row["doi"] is None and row["rankings"] == []
        assert easyscholar.lookup_target(row) is None
    assert result[2]["arxiv_id"] is None and result[2]["pdf_url"] is None


def test_arxiv_candidate_conflict_prevents_import(monkeypatch):
    monkeypatch.setattr(library, "open_preprint", lambda _: (b"", {
        "title": "Unrelated Paper", "authors": ["Different Author"],
    }))
    with pytest.raises(ValueError, match="标题或作者"):
        library.import_preprint("2302.06180", expected={
            "title": "A trajectory study", "authors": ["Intended Author"],
        })


def test_title_search_requires_a_unique_matching_publication(monkeypatch):
    title = "Privacy preserving trajectory publication"

    def known(doi, first):
        return {
            "DOI": doi, "title": [title], "author": [{"given": first, "family": "Chen"}],
            "issued": {"date-parts": [[2025]]}, "type": "journal-article",
            "container-title": ["Verified Journal"],
        }

    matches = [known("10.1234/correct", "Alice"), known("10.1234/other", "Bob")]
    monkeypatch.setattr(publications, "get_json", lambda *_args, **_params: {"message": {"items": matches}})
    assert publications.crossref_title(title, "Alice Chen", 2025, 0)["doi"] == "10.1234/correct"
    matches.append(known("10.1234/ambiguous", "Alice"))
    assert publications.crossref_title(title, "Alice Chen", 2025, 1) is None
    assert sources.doi_from_link("https://dl.acm.org/doi/abs/10.1145/3778164") == "10.1145/3778164"


def test_library_groups_versions_and_keeps_old_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(research, "DATA", tmp_path)
    title = "A trajectory privacy study"
    metadata = {"title": title, "doi": "10.48550/arxiv.2302.06180", "arxiv_id": "2302.06180v1",
                "fulltext_source": "https://arxiv.org/pdf/2302.06180v1"}
    old_pdf = make_pdf(title)
    with pymupdf.open(stream=old_pdf, filetype="pdf") as document:
        document.new_page().insert_text((45, 55), "Appendix for the updated revision.")
        new_pdf = document.tobytes()
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        old = library.insert_paper(old_pdf, "v1.pdf", metadata=metadata)
        with store.database() as conn:
            old_evidence = conn.execute("SELECT id FROM evidence WHERE paper_id=?", (old["id"],)).fetchone()["id"]
        new = library.insert_paper(new_pdf, "v3.pdf", metadata={
            **metadata, "arxiv_id": "2302.06180v3", "fulltext_source": "https://arxiv.org/pdf/2302.06180v3",
        })
        catalog = client.get("/api/papers").json()
        assert len(catalog) == 1 and catalog[0]["id"] == new["id"]
        assert [version["id"] for version in catalog[0]["versions"]] == [new["id"], old["id"]]
        assert client.get(f"/api/papers/{old['id']}/pdf").content == old_pdf
        assert client.get(f"/api/papers/{new['id']}/pdf").content == new_pdf
        assert client.get(f"/api/evidence/{old_evidence}").json()["paper_id"] == old["id"]
        assert library.import_preprint("2302.06180v1")["id"] == old["id"]
        assert library.insert_paper(old_pdf, "again.pdf", metadata=metadata)["id"] == old["id"]
        assert app.ResearchRequest(topic="Compare selected papers", paper_ids=[old["id"], new["id"]]).paper_ids == [old["id"]]
        other = library.insert_paper(make_pdf(title), "same-title.pdf", metadata={
            "title": title, "doi": "10.1234/unrelated",
        })
        assert len(client.get("/api/papers").json()) == 2
        assert store.distinct_paper_ids([new["id"], other["id"]]) == [new["id"], other["id"]]


def test_subtitle_is_part_of_the_registered_title_and_old_conflicts_are_rechecked(monkeypatch):
    official = sources.crossref_record({
        "DOI": "10.14778/2809974.2809978", "title": ["DPT"],
        "subtitle": ["differentially private trajectory synthesis using hierarchical reference systems"],
        "author": [{"given": "Xi", "family": "He"}], "type": "journal-article",
        "issued": {"date-parts": [[2015]]}, "container-title": ["Proceedings of the VLDB Endowment"],
    })
    monkeypatch.setattr(publications, "crossref_records", lambda *_: {official["doi"]: official})
    candidate = {
        "title": official["title"], "indexed_doi": official["doi"], "doi": None,
        "authors": ["Xi He"], "year": 2015, "venue": "", "source": "OpenAlex",
        "publication_status": "conflict", "arxiv_id": None,
    }
    publications.verify_publications([candidate])
    assert candidate["publication_status"] == "verified" and candidate["doi"] == official["doi"]


def test_search_stream_yields_partial_hits_before_slow_query_and_registry(monkeypatch):
    def search(query, *_):
        if query == "slow":
            time.sleep(0.3)
        return [
            {"title": f"{query} Paper {i}", "authors": ["Alice Author"], "year": 2025,
             "doi": f"10.1234/{query}{i}", "venue": "Journal", "source": "OpenAlex", "index_id": f"{query}{i}"}
            for i in range(6)
        ], "OpenAlex", 100, True

    def verify(rows):
        time.sleep(0.15)
        for row in rows:
            row.update(publication_status="verified", venue_kind="journal", identity_title=row["title"])
            row["merge_keys"] = [f"doi:{row['doi']}"]

    monkeypatch.setattr(discovery, "index_search", search)
    monkeypatch.setattr(discovery, "verify_publications", verify)
    monkeypatch.setattr(discovery, "annotate_rankings", lambda _: None)
    monkeypatch.setattr(discovery, "attach_lookup", lambda _: None)
    generator = discovery.stream_discovery(["fast", "slow"])
    event, initial = next(generator)
    assert initial["items"] == []
    event, first = next(generator)
    assert len(first["items"]) == 6 and first["upstream_counts"][0]["query"] == "fast"
    assert all(row["publication_status"] == "pending" and row["doi"] is None and row["venue"] == "" for row in first["items"])
    snapshots = [data for event, data in generator if event == "results"]
    assert any(0 < sum(row["publication_status"] == "verified" for row in state["items"]) < 12 for state in snapshots)
    assert snapshots[-1]["done"] and len(snapshots[-1]["items"]) == 12
    assert all(row["publication_status"] == "verified" for row in snapshots[-1]["items"])
    assert snapshots[-1]["next_page"] == 2


def test_stream_year_filter_applies_before_and_after_verification(monkeypatch):
    def search(*_):
        return [
            {"title": f"Paper {i}", "authors": ["Alice Author"], "year": year,
             "doi": None, "venue": "", "source": "OpenAlex", "index_id": str(i)}
            for i, year in enumerate([2020, None, 2024, 2025])
        ], "OpenAlex", 4, False

    def verify(rows):
        for row in rows:
            row.update(publication_status="unverified", identity_title=sources.normalize(row["title"]))
            if row["index_id"] == "3":
                row.update(year=2021, publication_status="verified")
            row["merge_keys"] = publications.identity_keys(row)
        return rows

    monkeypatch.setattr(discovery, "index_search", search)
    monkeypatch.setattr(discovery, "verified_batch", verify)
    states = [data for event, data in discovery.stream_discovery(["test"], 2023, 2025) if event == "results"]
    assert {row["index_id"] for row in states[1]["items"]} == {"2", "3"}
    assert {row["index_id"] for row in states[-1]["items"]} == {"2"}
    assert all(2023 <= row["year"] <= 2025 for state in states for row in state["items"])


def test_stream_verification_failure_keeps_results_and_reports_warning(monkeypatch):
    def search(*_):
        return [{"title": "Paper", "authors": ["Alice Author"], "year": 2024,
                 "doi": None, "venue": "", "source": "OpenAlex", "index_id": "1"}], "OpenAlex", 1, False

    def fail(_):
        raise ValueError("Malformed provider response")

    monkeypatch.setattr(discovery, "index_search", search)
    monkeypatch.setattr(discovery, "verified_batch", fail)
    states = [data for event, data in discovery.stream_discovery(["test"]) if event == "results"]
    assert states[0]["warnings"] == []
    assert states[-1]["done"] and len(states[-1]["warnings"]) == 1
    assert states[-1]["items"][0]["publication_status"] == "unverified"
    assert states[-1]["items"][0]["doi"] is None


def test_reading_notes_persist_validate_pages_and_export(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        paper = library.insert_paper(make_pdf("Notes study"), "notes.pdf")
        url = f"/api/papers/{paper['id']}/notes"
        assert client.get(url).json()["text"] == ""
        note = {"text": "## Method\n\n$\\epsilon = 1$\n中文笔记", "page": 2}
        assert client.put(url, json=note).status_code == 200
        assert client.get(url).json()["text"] == note["text"]
        for page in [0, 3]:
            assert client.put(url, json={**note, "page": page}).status_code == 422
        assert client.get(url).json()["page"] == 2
        exported = client.get(url + ".md")
        assert exported.status_code == 200 and note["text"] in exported.text
        assert "PDF 第 2 页" in exported.text
        other = library.insert_paper(make_pdf("Other study"), "other.pdf")
        assert client.get(f"/api/papers/{other['id']}/notes").json()["text"] == ""
        assert client.get('/api/papers/' + '0' * 32 + '/notes').status_code == 404
        assert client.put(url, json={"text": "", "page": None}).status_code == 200
        assert client.get(url).json()["text"] == ""


def test_annotations_are_version_scoped_and_validate_geometry(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        first = library.insert_paper(make_pdf("Annotated study"), "one.pdf")
        other = library.insert_paper(make_pdf("Other version"), "two.pdf")
        url = f"/api/papers/{first['id']}/annotations"
        payload = {"page": 1, "quote": "local differential privacy", "note": "理解隐私保证",
                   "rects": [{"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.02}]}
        response = client.post(url, json=payload)
        assert response.status_code == 200
        item = response.json()
        assert client.get(url).json() == [item]
        assert client.get(f"/api/papers/{other['id']}/annotations").json() == []
        assert client.post(url, json={**payload, "page": 3}).status_code == 422
        assert client.post(url, json={**payload, "rects": [{"x": 0.9, "y": 0.2, "width": 0.3, "height": 0.1}]}).status_code == 422
        assert client.delete(f"/api/papers/{other['id']}/annotations/{item['id']}").status_code == 404
        assert len(client.get(url).json()) == 1
        assert client.delete(f"{url}/{item['id']}").status_code == 200
        assert client.get(url).json() == []


def test_model_settings_encrypt_secret_and_prevent_reuse_on_new_host(tmp_path, monkeypatch):
    from pia import models
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.delenv("PIA_MODEL_API_KEY", raising=False)
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        body = {"base_url": "https://models.example/v1", "model": "research-model", "api_key": "fake-test-secret"}
        result = client.put('/api/settings/model', json=body)
        assert result.status_code == 200 and result.json()['has_key']
        assert 'fake-test-secret' not in result.text
        assert 'fake-test-secret' not in client.get('/api/settings/model').text
        with store.database() as conn:
            stored = conn.execute('SELECT secret FROM model_settings').fetchone()['secret']
        assert 'fake-test-secret' not in stored
        assert models.configured()['api_key'] == 'fake-test-secret'
        assert client.get('/api/status').json()['model_enabled']
        assert client.put('/api/settings/model', json={**body, 'model': 'next', 'api_key': ''}).status_code == 200
        assert models.configured()['api_key'] == 'fake-test-secret'
        assert client.put('/api/settings/model', json={**body, 'base_url': 'https://other.example/v1', 'api_key': ''}).status_code == 422
        assert client.put('/api/settings/model', json={**body, 'base_url': 'http://remote.example/v1'}).status_code == 422
        assert models.configured()['base_url'] == body['base_url']


def test_reading_chat_persists_history_and_checks_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        paper = library.insert_paper(make_pdf("Chat paper"), "chat.pdf")
        url = f"/api/papers/{paper['id']}/chat"
        first = client.post(url, json={"question": "local differential privacy"})
        assert first.status_code == 200 and first.json()['references']
        assert len(client.get(url).json()) == 1
        invalid = client.post(url, json={"question": "解释原文", "selection": {"page": 1, "quote": "This text is absent from this paper"}})
        assert invalid.status_code == 422
        assert len(client.get(url).json()) == 1
        assert client.post(url, json={"question": "翻译原文", "action": "translate"}).status_code == 422
        monkeypatch.setattr(app, "model_enabled", lambda: True)
        captured = []
        def model(schema, instruction, data):
            captured.append(data)
            return schema(answer="这里解释局部差分隐私。")
        monkeypatch.setattr(research, "ask_model", model)
        translated = client.post(url, json={"question": "请翻译原文", "action": "translate", "use_model": True,
            "selection": {"page": 1, "quote": "We study local differential privacy for trajectory synthesis."}})
        assert translated.status_code == 200 and translated.json()['mode'] == 'model'
        assert captured[0]['history'][0]['question'] == 'local differential privacy'
        assert translated.json()['references'][0]['quote'] == captured[0]['selection']['quote']
        assert captured[0]['selection']['page'] == 1
        assert '翻译' in captured[0]['task']
        assert len(client.get(url).json()) == 2


def test_writing_projects_collect_notes_and_prevent_lost_updates(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        paper = library.insert_paper(make_pdf("Writing source"), "source.pdf")
        client.put(f"/api/papers/{paper['id']}/notes", json={"text": "研究动机材料", "page": 1})
        response = client.post('/api/writing', json={"title": "Trajectory study", "paper_ids": [paper['id']]})
        assert response.status_code == 200
        project = response.json()
        assert project['sources'][0]['note']['text'] == '研究动机材料'
        url = '/api/writing/' + project['id']
        assert client.put(url, json={"content": "# My draft", "revision": 0}).json()['revision'] == 1
        assert client.put(url, json={"content": "stale", "revision": 0}).status_code == 409
        assert client.get(url).json()['content'] == '# My draft'
        assert client.get(url+'/revisions/0').json()['content'] == project['content']
        assert len(client.get(url+'/revisions').json()) == 2


def test_change_project_sources_keeps_draft_and_notes(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'DATA', tmp_path)
    with TestClient(app.app, base_url='http://127.0.0.1') as client:
        paper = library.insert_paper(make_pdf('Added later'), 'later.pdf')
        project = client.post('/api/writing', json={'title':'Existing draft'}).json()
        url = '/api/writing/' + project['id'] + '/sources/' + paper['id']
        for included in [True, True, False]:
            result = client.put(url, json={'included':included}).json()
            assert result['paper_ids'] == ([paper['id']] if included else [])
            assert result['content'] == project['content'] and result['revision'] == 0
        assert store.get_paper(paper['id'])

def test_report_dimensions_follow_topic():
    request = {"topic": "古代城市空间的演变轨迹及档案发布史"}
    plan = research.plan({"request": request})["plan"]
    assert plan["queries"] == [request["topic"]]
    assert "主要发现与论点" in plan["focus"]
    assert "隐私与理论" not in plan["focus"] and "基线" not in plan["focus"]
    assert "评价指标" in research.report_dimensions({"topic": "康复训练的实证评估"})


def test_interdisciplinary_writing_export(tmp_path, monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile

    monkeypatch.setattr(store, "DATA", tmp_path)
    with TestClient(app.app, base_url="http://127.0.0.1") as client:
        title = "Archives & Urban Memory"
        paper = library.insert_paper(make_pdf(title), "history.pdf", metadata={
            "title": title, "authors": ["Ada Smith", "Bo Chen"], "year": 2024,
            "venue": "History Studies", "venue_kind": "journal",
        })
        project = client.post("/api/writing", json={
            "title": "City archives", "outline": "general", "paper_ids": [paper["id"]],
        }).json()
        assert "材料与分析" in project["content"]
        key = "pia" + paper["id"]
        tex = r"\documentclass{article}\begin{document}See \cite{" + key + r"}.\bibliographystyle{plain}\bibliography{references}\end{document}"
        path = "/api/writing/" + project["id"] + "/latex"
        response = client.post(path + "/export", json={"content": tex})
        assert response.status_code == 200
        with ZipFile(BytesIO(response.content)) as archive:
            assert archive.read("main.tex").decode() == tex
            bib = archive.read("references.bib").decode()
            assert "@article{" + key in bib and r"Archives \& Urban Memory" in bib
            assert "Ada Smith and Bo Chen" in bib
