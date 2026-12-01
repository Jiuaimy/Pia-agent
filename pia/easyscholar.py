import hashlib
import html
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

import httpx

from . import store
from .rankings import NON_MAIN_TRACK, PVLDB_NAMES, is_legacy_cas, venue_key

SOURCE = "https://www.easyscholar.cc/"
API_URL = SOURCE + "open/getPublicationRank"
LOGGER = logging.getLogger(__name__)
CACHE_SECONDS = {"ready": 7 * 86400, "not_found": 86400, "unavailable": 120}
IN_FLIGHT = set()
LOCK = Lock()
EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="easyScholar")
next_request = 0.0
retry_after = 0.0


def enabled():
    return bool(os.getenv("EASYSCHOLAR_API_KEY", "").strip())


def lookup_target(paper):
    if paper.get("publication_status") != "verified":
        return None
    venue = " ".join(html.unescape(paper.get("venue") or "").split())
    entries = [item for item in paper.get("rankings", []) if not item.get("association")]
    kind = paper.get("venue_kind") or (entries[0]["kind"] if entries else "")
    if venue_key(venue) in PVLDB_NAMES:
        kind = "journal"
    if kind not in {"", "journal", "conference"} or (paper.get("doi") or "").startswith("10.48550/arxiv."):
        return None
    if NON_MAIN_TRACK.search(venue) and kind != "journal":
        return None
    if kind == "conference" and any(entry["system"] == "CCF" for entry in entries):
        return None
    known = next((entry["venue"] for entry in entries if entry["kind"] == kind), venue)
    normalized = venue_key(known)
    if len(normalized) < 3 or len(known) > 260 or normalized.startswith(("arxiv", "biorxiv", "medrxiv")):
        return None
    if "…" in known or "..." in known:
        return None
    identity = f"{normalized}:conference" if kind == "conference" else normalized
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return key, known, kind


def parse_rankings(fields, venue, kind):
    entries = []

    def add(system, rank, category):
        entries.append({
            "system": system, "venue": venue, "rank": rank, "category": category,
            "provider": "easyScholar", "url": SOURCE, "year": None,
            "kind": "conference" if kind == "conference" else "journal",
        })

    ccf = str(fields.get("ccf") or "").strip()
    if re.fullmatch(r"[ABC](?:类)?", ccf):
        add("CCF", ccf[0], "推荐等级")
    if kind == "conference":
        return entries
    for key, category in (("sci", "SCI"), ("ssci", "SSCI")):
        quartile = str(fields.get(key) or "").strip()
        if re.fullmatch(r"Q[1-4]", quartile):
            add("JCR", quartile, category)
    zone = re.fullmatch(r"(.*?)\s*([1-4])\s*区", str(fields.get("sciUp") or "").strip())
    if zone:
        category = zone[1].strip()
        add("CAS", f"{zone[2]}区", f"升级版 · {category}" if category else "升级版")
    impact = str(fields.get("sciif") or "").strip()
    if re.fullmatch(r"\d{1,4}(?:\.\d{1,4})?", impact):
        add("IF", impact, "期刊影响因子")
    return entries


def fetch_rankings(venue, kind):
    global next_request, retry_after
    if time.monotonic() < retry_after:
        return "unavailable", []
    delay = next_request - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    next_request = time.monotonic() + 0.6
    try:
        response = httpx.get(
            API_URL, params={"secretKey": os.environ["EASYSCHOLAR_API_KEY"].strip(), "publicationName": venue},
            timeout=8,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 200:
            retry_after = time.monotonic() + CACHE_SECONDS["unavailable"]
            return "unavailable", []
        fields = ((payload.get("data") or {}).get("officialRank") or {}).get("all") or {}
        entries = parse_rankings(fields, venue, kind)
        return ("ready" if entries else "not_found"), entries
    except (httpx.HTTPError, ValueError, AttributeError):
        # HTTP errors can include the query string, so keep provider URLs out of logs.
        retry_after = time.monotonic() + CACHE_SECONDS["unavailable"]
        return "unavailable", []


def cache_result(key, venue, kind):
    try:
        status, entries = fetch_rankings(venue, kind)
        with store.database() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO easy_scholar_cache VALUES (?, ?, ?, ?)",
                (key, status, json.dumps(entries, ensure_ascii=False), time.time() + CACHE_SECONDS[status]),
            )
    except Exception as error:
        LOGGER.warning("Could not cache venue rankings (%s)", type(error).__name__)
    finally:
        with LOCK:
            IN_FLIGHT.discard(key)


def read_cache(keys):
    if not keys:
        return {}
    slots = ",".join("?" for _ in keys)
    with store.database() as conn:
        rows = conn.execute(
            f"SELECT cache_key, status, rankings FROM easy_scholar_cache WHERE cache_key IN ({slots}) AND expires_at>?",
            (*keys, time.time()),
        )
        cached = {}
        for row in rows:
            rankings = [entry for entry in json.loads(row["rankings"]) if not is_legacy_cas(entry)]
            status = "not_found" if row["status"] == "ready" and not rankings else row["status"]
            cached[row["cache_key"]] = {"status": status, "rankings": rankings}
        return cached


def schedule_targets(targets):
    with LOCK:
        unqueued = [(key, venue, kind) for key, venue, kind in targets if key not in IN_FLIGHT]
        cached = read_cache([key for key, _, _ in unqueued])
        for key, venue, kind in unqueued:
            if key not in cached:
                IN_FLIGHT.add(key)
                EXECUTOR.submit(cache_result, key, venue, kind)


def attach_lookup(records):
    for paper in records:
        if paper.get("publication_status") != "verified":
            paper.pop("easy_scholar", None)
        if "rankings" in paper:
            paper["rankings"] = [entry for entry in paper["rankings"] if not is_legacy_cas(entry)]
        if lookup := paper.get("easy_scholar"):
            lookup["rankings"] = [entry for entry in lookup.get("rankings", []) if not is_legacy_cas(entry)]
    if not enabled():
        return
    targets = [(paper, target) for paper in records if (target := lookup_target(paper))]
    cached = read_cache(list(dict.fromkeys(target[0] for _, target in targets)))
    missing = {}
    for paper, (key, venue, kind) in targets:
        info = cached.get(key)
        if info is None:
            missing[key] = (key, venue, kind)
            info = {"status": "pending", "rankings": []}
        paper["easy_scholar"] = {"key": key, "kind": kind, **info}
    schedule_targets(missing.values())


def lookup_updates(keys):
    with LOCK:
        pending = IN_FLIGHT.intersection(keys)
    cached = read_cache(keys)
    return {
        key: cached.get(key) or {"status": "pending" if key in pending else "unavailable", "rankings": []}
        for key in keys
    }


def combined_rankings(paper):
    if paper.get("publication_status") != "verified":
        return []
    local = paper.get("rankings", [])
    systems = {entry["system"] for entry in local}
    remote = (paper.get("easy_scholar") or {}).get("rankings", [])
    return [*local, *(entry for entry in remote if entry["system"] not in systems)]
