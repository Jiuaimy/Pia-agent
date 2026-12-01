import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import httpx

from .sources import (
    ARXIV_DOI, CROSSREF_SOURCE, FORMAL_VENUE_KINDS, PRIVTRACE_PUBLICATION, clean_doi,
    correct_publication, crossref_record, get_json, normalize,
)

REGISTRY_FIELDS = "DOI,title,subtitle,author,issued,type,container-title,ISSN"

def author_key(name):
    words = normalize(name).split()
    return " ".join(sorted(words)) if len(words) >= 2 else ""


def authors_match(left, right):
    a = {author_key(name) for name in left} - {""}
    b = {author_key(name) for name in right} - {""}
    return not a or not b or bool(a & b)


def doi_hint(record):
    value = record.get("doi") or record.get("indexed_doi")
    try:
        return clean_doi(value) if value else None
    except ValueError:
        return None


@lru_cache(maxsize=128)
def crossref_records(dois, _day):
    # Repeated DOI filters are ORed by Crossref. Resolve a page with a single request.
    response = get_json(
        "https://api.crossref.org/works",
        filter=",".join(f"doi:{doi}" for doi in dois),
        rows=len(dois), select=REGISTRY_FIELDS, timeout=8,
    )
    records = {}
    for item in response["message"]["items"]:
        try:
            record = crossref_record(item)
        except (KeyError, TypeError, ValueError):
            continue
        if record["doi"] in dois:
            records[record["doi"]] = record
    return records


@lru_cache(maxsize=512)
def crossref_title(title, author, year, _day):
    matches = {}
    try:
        response = get_json(
            "https://api.crossref.org/works", timeout=4,
            **{"query.title": title, "query.author": author, "rows": 5, "select": REGISTRY_FIELDS},
        )
        for item in response["message"]["items"]:
            record = crossref_record(item)
            if (record["venue_kind"] in FORMAL_VENUE_KINDS and record["venue"] and record["authors"]
                and record["year"] and abs(record["year"] - year) <= 1
                and normalize(record["title"]) == normalize(title)
                and author_key(record["authors"][0]) == author_key(author)):
                matches[record["doi"]] = record
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return None
    return next(iter(matches.values())) if len(matches) == 1 else None


def title_query(record):
    authors = record.get("authors") or []
    year = record.get("year")
    if authors and author_key(authors[0]) and isinstance(year, int):
        return record["title"], authors[0], year
    return None


def identity_keys(record):
    keys = []
    if record.get("publication_status") == "verified":
        if doi := record.get("doi"):
            keys.append(f"doi:{doi}")
        elif url := record.get("url"):
            keys.append(f"publication:{url}")
    if doi := record.get("repository_doi"):
        keys.append(f"repository:{doi}")
    if identifier := record.get("arxiv_id"):
        keys.append(f"arxiv:{identifier.split('v')[0]}")
    if index_id := record.get("index_id"):
        keys.append(f"index:{record['source']}:{index_id}")
    authors = record.get("authors") or []
    if authors and (author := author_key(authors[0])) and record.get("publication_status") != "conflict":
        keys.append(f"title-author:{normalize(record['title'])}:{author}")
    return keys


def publication_identity(record):
    if record.get("publication_status") == "verified":
        return record.get("doi") or record.get("url")
    return None


def same_candidate(left, right):
    a, b = publication_identity(left), publication_identity(right)
    if a and b:
        return a == b
    return (left["identity_title"] == right["identity_title"]
            and authors_match(left.get("authors") or [], right.get("authors") or []))


def verify_publications(records):
    unchecked = [record for record in records if (
        record.get("publication_status") in {None, "pending"}
        or (record.get("publication_status") == "conflict" and record.get("publication_check_version") != 2)
    )]
    for record in unchecked:
        correct_publication(record)
    dois = sorted({
        doi for record in unchecked
        if record.get("publication_source") not in {CROSSREF_SOURCE, PRIVTRACE_PUBLICATION["publication_source"]}
        and (doi := doi_hint(record)) and not doi.startswith(ARXIV_DOI)
    })
    day = int(time.time() // 86400)
    registered = {}
    for offset in range(0, len(dois), 30):
        try:
            registered.update(crossref_records(tuple(dois[offset:offset + 30]), day))
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            continue
    # Google Scholar sometimes returns a publisher link without an embedded DOI.
    queries = list(dict.fromkeys(
        query for record in unchecked
        if record["source"] == "Google Scholar" and not doi_hint(record)
        and not record.get("publication_source") and (query := title_query(record))
    ))[:6]
    by_title = {}
    if queries:
        with ThreadPoolExecutor(max_workers=2) as pool:
            by_title = dict(zip(queries, pool.map(lambda query: crossref_title(*query, day), queries)))
    for record in unchecked:
        provider = record.get("publication_source")
        hint = doi_hint(record)
        authoritative = record if provider == CROSSREF_SOURCE else (
            registered.get(hint) if hint else by_title.get(title_query(record))
        )
        if provider == PRIVTRACE_PUBLICATION["publication_source"] and record.get("url") == PRIVTRACE_PUBLICATION["url"]:
            status = "verified"
        elif authoritative and (
            normalize(authoritative["title"]) != normalize(record["title"])
            or not authors_match(record.get("authors") or [], authoritative.get("authors") or [])
        ):
            status = "conflict"
            record.update(url=record.get("index_url"), arxiv_id=None, pdf_url=None, citations=None)
        elif authoritative and (
            authoritative.get("venue_kind") in FORMAL_VENUE_KINDS
            and authoritative.get("venue") and authoritative.get("year") and authoritative.get("authors")
        ):
            status = "verified"
            for field in ("title", "authors", "year", "venue", "venue_kind", "doi", "url", "issns"):
                record[field] = authoritative[field]
            record["publication_source"] = CROSSREF_SOURCE
        elif (authoritative or record).get("venue_kind") == "preprint" or (hint or "").startswith(ARXIV_DOI):
            status = "preprint"
        elif record.get("venue_kind") == "repository" or record.get("repository_url"):
            status = "repository"
        else:
            status = "unverified"

        record["publication_status"] = status
        record["publication_check_version"] = 2
        if status != "verified":
            record.update(
                indexed_doi=hint, indexed_venue=record.get("venue"),
                doi=None, venue="", venue_kind=status, issns=[], publication_source=None,
            )
            record.pop("easy_scholar", None)
        record["identity_title"] = normalize(record["title"])
        record["merge_keys"] = identity_keys(record)
