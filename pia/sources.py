import html
import os
import re
import unicodedata
from itertools import zip_longest
from typing import Literal
from urllib.parse import quote, unquote, urlencode, urlsplit

import httpx

MAX_PDF = 20 * 1024 * 1024
ARXIV_ID = re.compile(r"\d{4}\.\d{4,5}(?:v[1-9]\d*)?", re.I)
ARXIV_DOI = "10.48550/arxiv."
SAMPLE_IDS = ("2302.06180v1", "2404.11450v1")
PAGE_SIZE = 20
SearchSource = Literal["openalex", "scholar"]
SearchOrder = Literal["relevance", "year", "citations", "fulltext"]
FORMAL_VENUE_KINDS = {"journal", "conference"}
CROSSREF_SOURCE = "Crossref DOI 注册记录"

# Bibliographic corrections verified against the publisher's own proceedings.
PRIVTRACE_PUBLICATION = {
    "title": "PrivTrace: Differentially Private Trajectory Synthesis by Adaptive Markov Models",
    "authors": [
        "Haiming Wang", "Zhikun Zhang", "Tianhao Wang", "Shibo He",
        "Michael Backes", "Jiming Chen", "Yang Zhang",
    ],
    "year": 2023,
    "venue": "USENIX Security Symposium",
    "venue_kind": "conference",
    "issns": [],
    "doi": None,
    "url": "https://www.usenix.org/conference/usenixsecurity23/presentation/wang-haiming",
    "pdf_url": "https://www.usenix.org/system/files/usenixsecurity23-wang-haiming.pdf",
    "publication_source": "USENIX 正式论文页",
    "arxiv_id": "2210.00581",
}
PRIVTRACE_REPOSITORY_DOI = "10.22028/d291-47504"

TRAJECTORY_QUERIES = {
    "轨迹发布": (
        "privacy-preserving trajectory data publishing",
        "differentially private trajectory synthesis",
    ),
    "轨迹数据发布": (
        "privacy-preserving trajectory data publishing",
        "differentially private trajectory synthesis",
    ),
    "差分隐私轨迹发布": (
        "differentially private trajectory publication",
        "differentially private trajectory synthesis",
    ),
    "局部差分隐私轨迹发布": (
        "locally differentially private trajectory publication",
        "locally differentially private trajectory synthesis",
    ),
    "轨迹收集": ("locally differentially private trajectory collection",),
    "轨迹合成": ("privacy-preserving trajectory synthesis",),
}
TRAJECTORY_TERMS = {query for variants in TRAJECTORY_QUERIES.values() for query in variants}
TRAJECTORY_TITLE = re.compile(
    r"\b(?:trajectory|trajectories|(?:location|mobility|gps) (?:data|traces?))\b|轨迹"
)


class ScholarUnavailable(Exception):
    pass


def normalize(text):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))


def discovery_queries(text):
    return list(TRAJECTORY_QUERIES.get(normalize(text), (text,)))


def scholar_enabled():
    return bool(os.getenv("SERPAPI_API_KEY", "").strip())


def public_link(value):
    if not isinstance(value, str) or re.search(r"[\s<>\\\x00-\x1f\x7f]", value):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme in {"http", "https"} and parts.hostname and parts.username is None:
            return value
    except ValueError:
        pass
    return None


def clean_doi(value):
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip(), flags=re.I)
    doi = unquote(doi).lower()
    if not re.fullmatch(r"10\.\d{4,9}/[-._;()/:a-z0-9+]{1,170}", doi):
        raise ValueError("DOI 格式有误。")
    return doi


def doi_from_link(value):
    if value:
        parts = urlsplit(value)
        if parts.hostname in {"doi.org", "dx.doi.org"}:
            candidate = parts.path.lstrip("/")
        else:
            match = re.search(r"/(10\.\d{4,9}/.+)$", unquote(parts.path), re.I)
            candidate = match[1] if match else ""
        try:
            return clean_doi(candidate) if candidate else None
        except ValueError:
            pass
    return None


def correct_publication(record):
    if record.get("publication_source") == PRIVTRACE_PUBLICATION["publication_source"]:
        return False
    title = normalize(record["title"])
    final_title = normalize(PRIVTRACE_PUBLICATION["title"])
    if title not in {final_title, final_title.removesuffix("s")}:
        return False
    doi = record.get("doi")
    by_identifier = PRIVTRACE_REPOSITORY_DOI in {doi, record.get("repository_doi")} or (
        record.get("arxiv_id") or ""
    ).split("v")[0] == PRIVTRACE_PUBLICATION["arxiv_id"]
    official_url = record.get("url") == PRIVTRACE_PUBLICATION["url"]
    if not by_identifier and not official_url:
        return False
    if doi == PRIVTRACE_REPOSITORY_DOI:
        record.update(repository_name=record.get("venue"), repository_url=record.get("url"), repository_doi=doi)
    if not official_url:
        record["citations"] = None
    record.update(PRIVTRACE_PUBLICATION)
    record.pop("easy_scholar", None)
    return True


def merge_publication(existing, candidate):
    current_formal = existing.get("venue_kind") in FORMAL_VENUE_KINDS
    candidate_formal = candidate.get("venue_kind") in FORMAL_VENUE_KINDS
    fills = ("arxiv_id", "pdf_url", "repository_name", "repository_url", "repository_doi")
    if candidate_formal and (not current_formal or (
        candidate.get("publication_source") and not existing.get("publication_source")
    )):
        for field in ("title", "authors", "year", "venue", "venue_kind", "issns", "doi", "url",
                      "source", "citations", "publication_source", "publication_status", "identity_title"):
            existing[field] = candidate.get(field)
        if candidate.get("pdf_url"):
            existing["pdf_url"] = candidate["pdf_url"]
    elif current_formal == candidate_formal and candidate.get("url") == existing.get("url"):
        fills += ("doi", "issns")
        if existing.get("citations") is None:
            existing["citations"] = candidate.get("citations")
    for field in fills:
        if candidate.get(field) and not existing.get(field):
            existing[field] = candidate[field]


def arxiv_id(*values):
    for value in values:
        if not value:
            continue
        if value.lower().startswith(ARXIV_DOI):
            candidate = value[len(ARXIV_DOI):]
        else:
            parsed = urlsplit(value)
            if parsed.hostname not in {"arxiv.org", "www.arxiv.org"}:
                continue
            candidate = parsed.path.rsplit("/", 1)[-1].removesuffix(".pdf")
        if ARXIV_ID.fullmatch(candidate):
            return candidate.lower()
    return None


def get_json(url, *, timeout=12, **params):
    response = httpx.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    return response.json()


def crossref_record(item):
    title = (item.get("title") or [""])[0]
    subtitle = (item.get("subtitle") or [""])[0]
    if subtitle and normalize(subtitle) not in normalize(title):
        title = f"{title.rstrip(': ')}: {subtitle}"
    date = (item.get("issued") or {}).get("date-parts", [[None]])[0]
    kind = {"journal-article": "journal", "proceedings-article": "conference", "posted-content": "preprint"}
    doi = clean_doi(item["DOI"])
    return {
        "title": html.unescape(re.sub(r"<[^>]+>", "", title)),
        "authors": [
            " ".join(filter(None, [author.get("given"), author.get("family")]))
            or author.get("name", "")
            for author in item.get("author", [])
        ],
        "year": date[0] if date else None,
        "doi": doi,
        "index_id": doi,
        "venue": html.unescape((item.get("container-title") or [""])[0]),
        "venue_kind": kind.get(item.get("type"), "other"),
        "issns": item.get("ISSN") or [],
        "source": "Crossref",
        "publication_source": CROSSREF_SOURCE,
        "url": f"https://doi.org/{quote(doi, safe='/')}",
        "arxiv_id": arxiv_id(item["DOI"], item.get("resource", {}).get("primary", {}).get("URL")),
        "citations": item.get("is-referenced-by-count"),
        "pdf_url": None,
    }


def resolve_doi(doi):
    doi = clean_doi(doi)
    encoded = quote(doi, safe="/")
    if not doi.startswith(ARXIV_DOI):
        try:
            record = crossref_record(get_json(f"https://api.crossref.org/works/{encoded}")["message"])
            if record["doi"] == doi and record["title"]:
                return record
            raise ValueError("注册机构返回的 DOI 或标题与查询不符。")
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise
    try:
        item = get_json(f"https://api.datacite.org/dois/{encoded}")["data"]["attributes"]
    except httpx.HTTPStatusError as error:
        if error.response.status_code == 404:
            raise ValueError("Crossref / DataCite 未返回该 DOI 的注册记录。") from error
        raise
    title = (item.get("titles") or [{}])[0].get("title", "")
    if not title or clean_doi(item["doi"]) != doi:
        raise ValueError("注册机构返回的 DOI 或标题与查询不符。")
    return {
        "title": title,
        "authors": [author["name"] for author in item.get("creators", []) if author.get("name")],
        "year": item.get("publicationYear"),
        "doi": doi,
        "venue": item.get("publisher") or "",
        "source": "DataCite",
        "url": f"https://doi.org/{encoded}",
        "arxiv_id": arxiv_id(doi, item.get("url")),
        "citations": item.get("citationCount"),
    }


def openalex_record(item):
    primary = item.get("primary_location") or {}
    primary_source = primary.get("source") or {}
    locations = [
        primary,
        item.get("best_oa_location"),
        *(item.get("locations") or []),
    ]
    locations = [location for location in locations if location]
    urls = [url for location in locations for url in (location.get("pdf_url"), location.get("landing_page_url"))]
    pdf_urls = [
        public_link(location.get("pdf_url"))
        for location in locations if location.get("is_oa")
    ]
    doi = item.get("doi")
    try:
        doi = clean_doi(doi) if doi else None
    except ValueError:
        doi = None
    published = next((
        location for location in locations if location.get("version") == "publishedVersion"
        and (location.get("source") or {}).get("type") in FORMAL_VENUE_KINDS
    ), None)
    venue = (published.get("source") or {}) if published else primary_source
    channel = venue.get("type") or ""
    url = f"https://doi.org/{quote(doi, safe='/')}" if doi else public_link(item["id"])
    record = {}
    if primary_source.get("type") == "repository":
        record.update(repository_name=primary_source.get("display_name"),
                      repository_url=public_link(primary.get("landing_page_url")) or url, repository_doi=doi)
        if not published and item.get("type") != "preprint":
            venue = {}
            doi = None
    if published:
        location_url = public_link(published.get("landing_page_url"))
        if published is not primary:
            doi = doi_from_link(location_url)
        url = location_url or url
    elif item.get("type") == "preprint":
        channel = "preprint"
    return record | {
        "title": item.get("display_name") or "",
        "index_id": item["id"],
        "index_url": public_link(item["id"]),
        "authors": [
            entry["author"]["display_name"] for entry in (item.get("authorships") or [])
            if entry.get("author", {}).get("display_name")
        ],
        "year": item.get("publication_year"),
        "doi": doi,
        "venue": venue.get("display_name") or "",
        "venue_kind": channel,
        "issns": list(dict.fromkeys(filter(None, [venue.get("issn_l"), *(venue.get("issn") or [])]))),
        "source": "OpenAlex",
        "url": url,
        "arxiv_id": arxiv_id(doi, record.get("repository_doi"), *urls),
        "citations": item.get("cited_by_count"),
        "pdf_url": next((url for url in pdf_urls if url), None),
    }


def scholar_record(item):
    title = item.get("title") or ""
    publication = item.get("publication_info") or {}
    summary = publication.get("summary") or ""
    publication_parts = summary.split(" - ")
    date_field = publication_parts[-2] if len(publication_parts) >= 3 else ""
    year_match = re.search(r"\b((?:18|19|20)\d{2})\s*$", date_field)
    links = [
        public_link(resource.get("link"))
        for resource in (item.get("resources") or [])
        if (resource.get("file_format") or "").upper() == "PDF"
    ]
    link = public_link(item.get("link"))
    inline = item.get("inline_links") or {}
    count = (inline.get("cited_by") or {}).get("total")
    doi = doi_from_link(link)
    search_url = "https://scholar.google.com/scholar?" + urlencode({"q": title})
    return {
        "title": title,
        "index_id": item.get("result_id"),
        "index_url": search_url,
        "authors": [author["name"] for author in (publication.get("authors") or []) if author.get("name")],
        "year": int(year_match[1]) if year_match else None,
        "doi": doi,
        "venue": date_field[:year_match.start()].strip(" ,") if year_match else "",
        "venue_kind": "preprint" if arxiv_id(doi, link) else "",
        "source": "Google Scholar",
        "url": link or search_url,
        "arxiv_id": arxiv_id(doi, link, *links),
        "citations": count if type(count) is int and count >= 0 else None,
        "pdf_url": next((url for url in links if url), None),
    }


def scholar_search(query, since, until, page):
    if not scholar_enabled():
        raise ScholarUnavailable("Google 学术需要在项目 .env 中配置 SERPAPI_API_KEY。")
    params = {
        "engine": "google_scholar", "q": query, "num": PAGE_SIZE, "as_vis": 1,
        "start": (page - 1) * PAGE_SIZE,
        "api_key": os.environ["SERPAPI_API_KEY"].strip(),
    }
    if since:
        params["as_ylo"] = since
    if until:
        params["as_yhi"] = until
    try:
        data = get_json("https://serpapi.com/search.json", **params)
        if data.get("error") or (data.get("search_metadata") or {}).get("status") == "Error":
            raise ScholarUnavailable("Google 学术请求失败，请检查 SerpApi 密钥或额度。")
        rows = data.get("organic_results") or []
        total = (data.get("search_information") or {}).get("total_results")
        more = (data.get("serpapi_pagination") or {}).get("next")
        return [scholar_record(item) for item in rows], "Google Scholar", total, bool(rows and more)
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        # Provider exceptions can contain the complete request URL, including the key.
        raise ScholarUnavailable("Google 学术请求失败，请检查 SerpApi 密钥、额度或网络。") from None


def index_search(query, since, until, page, index=None):
    filters = {}
    if since:
        filters["from_publication_date"] = f"{since}-01-01"
    if until:
        filters["to_publication_date"] = f"{until}-12-31"
    alex_params = {"search": query, "per_page": PAGE_SIZE, "page": page}
    if filters:
        alex_params["filter"] = ",".join(f"{key}:{value}" for key, value in filters.items())
    if os.getenv("OPENALEX_API_KEY"):
        alex_params["api_key"] = os.environ["OPENALEX_API_KEY"]
    if index != "Crossref":
        try:
            result = get_json("https://api.openalex.org/works", **alex_params)
            rows = result["results"]
            total = (result.get("meta") or {}).get("count")
            if rows or total or index == "OpenAlex":
                more = page * PAGE_SIZE < total if isinstance(total, int) else len(rows) == PAGE_SIZE
                return [openalex_record(item) for item in rows], "OpenAlex", total, bool(rows and more)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            if index == "OpenAlex":
                raise
    params = {"query.bibliographic": query, "rows": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE}
    if filters:
        crossref_names = {"from_publication_date": "from-pub-date", "to_publication_date": "until-pub-date"}
        params["filter"] = ",".join(f"{crossref_names[key]}:{value}" for key, value in filters.items())
    if os.getenv("CROSSREF_EMAIL"):
        params["mailto"] = os.environ["CROSSREF_EMAIL"]
    result = get_json("https://api.crossref.org/works", **params)["message"]
    records = []
    for item in result["items"]:
        try:
            records.append(crossref_record(item))
        except (ValueError, KeyError):
            continue
    total = result.get("total-results")
    more = page * PAGE_SIZE < total if isinstance(total, int) else len(result["items"]) == PAGE_SIZE
    return records, "Crossref", total, bool(result["items"] and more)


def sort_candidates(records, order):
    field = {"year": "year", "citations": "citations"}.get(order)
    if field:
        return sorted(records, key=lambda item: -item[field] if item.get(field) is not None else float("inf"))
    if order == "fulltext":
        return sorted(records, key=lambda item: (not item.get("arxiv_id"), not item.get("pdf_url")))
    return records


def discover_page(queries, since=None, until=None, source="openalex", order="relevance", page=1, indexes=None):
    from .publications import same_candidate, verify_publications
    from .rankings import annotate_rankings

    if source == "scholar":
        fetched = [scholar_search(query, since, until, page) for query in queries]
    else:
        fetched = [
            index_search(query, since, until, page, index) if index else index_search(query, since, until, page)
            for query, index in zip(queries, indexes or [None] * len(queries))
        ]
    groups = [rows for rows, _, _, _ in fetched]
    totals = [
        {"query": query, "source": index, "total": total}
        for query, (_, index, total, _) in zip(queries, fetched)
    ]
    candidates = [
        (query, record)
        for group in zip_longest(*groups)
        for query, record in zip(queries, group)
        if record and (title := normalize(record["title"]))
        and (query not in TRAJECTORY_TERMS or TRAJECTORY_TITLE.search(title))
    ]
    verify_publications([record for _, record in candidates])

    by_identity = {}
    records = []
    for query, record in candidates:
        year = record.get("year")
        if (since and (year is None or year < since)) or (until and (year is None or year > until)):
            continue
        matches = {
            id(item): item for key in record["merge_keys"] for item in by_identity.get(key, [])
            if same_candidate(record, item)
        }
        if len(matches) == 1:
            existing = next(iter(matches.values()))
            if query not in existing["matched_queries"]:
                existing["matched_queries"].append(query)
            merge_publication(existing, record)
            existing["merge_keys"] = list(dict.fromkeys([*existing["merge_keys"], *record["merge_keys"]]))
        else:
            rank = (page - 1) * PAGE_SIZE * len(queries) + len(records)
            existing = {**record, "relevance_rank": rank, "matched_queries": [query]}
            records.append(existing)
        for key in existing["merge_keys"]:
            entries = by_identity.setdefault(key, [])
            if all(item is not existing for item in entries):
                entries.append(existing)
    annotate_rankings(records)
    return {
        "items": sort_candidates(records, order),
        "next_page": page + 1 if page < 500 and any(more for _, _, _, more in fetched) else None,
        "upstream_counts": totals,
    }


def discover_candidates(queries, since=None, until=None, source="openalex", order="relevance"):
    return discover_page(queries, since, until, source, order)["items"]


def discover(query, since=None, until=None, source="openalex", order="relevance"):
    return discover_candidates(discovery_queries(query), since, until, source, order)


def open_preprint(identifier):
    if not ARXIV_ID.fullmatch(identifier):
        raise ValueError("请输入形如 2302.06180v1 的 arXiv 编号。")
    base = identifier.lower().split("v")[0]
    metadata = resolve_doi(f"{ARXIV_DOI}{base}")
    pdf_url = f"https://arxiv.org/pdf/{identifier.lower()}"
    with httpx.stream("GET", pdf_url, timeout=25) as response:
        response.raise_for_status()
        pdf = bytearray()
        for block in response.iter_bytes(chunk_size=65536):
            pdf.extend(block)
            if len(pdf) > MAX_PDF:
                raise ValueError("PDF 超过 20 MiB。")
    return bytes(pdf), {**metadata, "arxiv_id": identifier.lower(), "fulltext_source": pdf_url}
