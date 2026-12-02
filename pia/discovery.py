import copy
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import httpx

from .easyscholar import attach_lookup
from .publications import identity_keys, same_candidate, verify_publications
from .rankings import annotate_rankings
from .sources import (
    PAGE_SIZE, TRAJECTORY_TERMS, TRAJECTORY_TITLE, ScholarUnavailable,
    index_search, merge_publication, normalize, scholar_search, sort_candidates,
)


def merge_results(records):
    items = []
    indexed = {}
    for record in sorted(records, key=lambda row: row["relevance_rank"]):
        matches = {
            id(item): item for key in record["merge_keys"] for item in indexed.get(key, [])
            if same_candidate(record, item)
        }
        if len(matches) == 1:
            item = next(iter(matches.values()))
            merge_publication(item, record)
            item["merge_keys"] = list(dict.fromkeys([*item["merge_keys"], *record["merge_keys"]]))
            item["matched_queries"] = list(dict.fromkeys([*item["matched_queries"], *record["matched_queries"]]))
        else:
            item = copy.deepcopy(record)
            items.append(item)
        for key in item["merge_keys"]:
            group = indexed.setdefault(key, [])
            if all(previous is not item for previous in group):
                group.append(item)
    return items


def pending_record(record):
    item = copy.deepcopy(record)
    item.update(
        indexed_doi=record.get("doi"), indexed_venue=record.get("venue"),
        doi=None, venue="", venue_kind="pending", publication_status="pending", rankings=[],
        identity_title=normalize(record["title"]), url=record.get("index_url") or record.get("url"),
        arxiv_id=None, pdf_url=None,
    )
    item["merge_keys"] = identity_keys(item)
    return item


def verified_batch(records):
    items = copy.deepcopy(records)
    verify_publications(items)
    annotate_rankings(items)
    attach_lookup(items)
    return items


def stream_discovery(queries, since=None, until=None, source="openalex", order="relevance", page=1, indexes=None):
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="paper-search")
    futures = {}
    rows, counts = {}, {}
    next_page = False
    errors = []

    def snapshot(done=False):
        visible = [
            row for row in rows.values()
            if (since is None and until is None)
            or (isinstance(row.get("year"), int)
                and (since is None or row["year"] >= since)
                and (until is None or row["year"] <= until))
        ]
        return {
            "items": sort_candidates(merge_results(visible), order),
            "upstream_counts": [counts[i] for i in sorted(counts)],
            "next_page": page + 1 if next_page and page < 500 else None,
            "done": done, "warnings": list(errors),
        }

    try:
        for i, query in enumerate(queries):
            if source == "scholar":
                future = pool.submit(scholar_search, query, since, until, page)
            else:
                future = pool.submit(index_search, query, since, until, page, indexes[i] if indexes else None)
            futures[future] = ("search", i)
        yield "results", snapshot()
        while futures:
            finished, _ = wait(futures, timeout=1, return_when=FIRST_COMPLETED)
            if not finished:
                yield "heartbeat", {}
            for future in finished:
                stage, i = futures.pop(future)
                try:
                    result = future.result()
                except (httpx.HTTPError, KeyError, TypeError, ValueError, ScholarUnavailable):
                    if stage == "search":
                        errors.append(f"检索式 {queries[i]} 请求失败，可重试。")
                        counts[i] = {"query": queries[i], "source": "Google Scholar" if source == "scholar" else "OpenAlex", "total": None}
                    else:
                        message = "部分候选的书目核验请求失败，已保留检索信息，可重新搜索重试。"
                        if message not in errors:
                            errors.append(message)
                    yield "results", snapshot()
                    continue
                if stage == "search":
                    found, provider, total, more = result
                    counts[i] = {"query": queries[i], "source": provider, "total": total}
                    next_page = next_page or more
                    accepted = []
                    for position, record in enumerate(found):
                        title = normalize(record["title"])
                        if not title or (queries[i] in TRAJECTORY_TERMS and not TRAJECTORY_TITLE.search(title)):
                            continue
                        item = {
                            **record, "matched_queries": [queries[i]],
                            "relevance_rank": (page - 1) * PAGE_SIZE * len(queries) + position * len(queries) + i,
                        }
                        rows[item["relevance_rank"]] = pending_record(item)
                        accepted.append(item)
                    # Publish this query's hits before waiting for registry checks.
                    yield "results", snapshot()
                    for start in range(0, len(accepted), 5):
                        futures[pool.submit(verified_batch, accepted[start:start + 5])] = ("verify", i)
                else:
                    for item in result:
                        rows[item["relevance_rank"]] = item
                    yield "results", snapshot()
        for row in rows.values():
            if row["publication_status"] == "pending":
                row.update(publication_status="unverified", venue_kind="unverified")
        yield "results", snapshot(done=True)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
