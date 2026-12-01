import csv
import html
import json
import re
import unicodedata
from collections import defaultdict
from functools import lru_cache

from . import store
from .sources import public_link

CATALOGS = store.ROOT / "pia" / "catalogs"
CCF_SOURCE = "https://www.ccf.org.cn/Academic_Evaluation/By_category/2026-03-31/870181.shtml"
IEEE_SOURCE = "https://open.ieee.org/wp-content/uploads/IEEE-Title-List-September-2026-CAPES.pdf"
PVLDB_SOURCE = "https://www.vldb.org/2027/call-for-research-track.html"
PVLDB_NAMES = {"proceedings of the vldb endowment", "proceedings of the vldb", "pvldb"}
NON_MAIN_TRACK = re.compile(r"\b(workshops?|companion|findings|demo|demos|posters?|doctoral consortium|short papers?)\b", re.I)


def venue_key(name):
    name = unicodedata.normalize("NFKC", html.unescape(name)).casefold().replace("&", " and ")
    return " ".join(re.findall(r"[^\W_]+", name))


def venue_names(name):
    normalized = venue_key(name)
    yield normalized
    # Keep track and companion names distinct before removing bibliographic wrappers.
    if NON_MAIN_TRACK.search(normalized):
        return
    stripped = re.sub(r"^(?:proceedings of (?:the )?|the )", "", normalized)
    stripped = re.sub(r"^(?:(?:19|20)\d{2} |\d+(?:st|nd|rd|th) )+", "", stripped)
    stripped = re.sub(r" (?:19|20)\d{2}$", "", stripped)
    yield stripped
    if re.search(r"\([A-Za-z][A-Za-z0-9-]{2,14}\)\s*$", name):
        yield stripped.rsplit(" ", 1)[0]


def issn_key(value):
    value = re.sub(r"[-\s]", "", value).upper()
    return value if re.fullmatch(r"\d{7}[\dX]", value) else ""


def is_legacy_cas(entry):
    return entry["system"] == "CAS" and "基础版" in entry.get("category", "")


@lru_cache(maxsize=1)
def bundled_rows():
    with (CATALOGS / "ccf-2026.json").open(encoding="utf-8") as file:
        ccf = json.load(file)
    with (CATALOGS / "jcr-ieee-2025.json").open(encoding="utf-8") as file:
        jcr = json.load(file)
    return [
        ("CCF", name, (), grade, 2026, category, CCF_SOURCE, kind, short)
        for kind, short, name, grade, category in ccf
    ] + [
        ("JCR", name, numbers, quartile, 2025, "IEEE 刊目所列 JIF 分区", IEEE_SOURCE, "journal", "")
        for name, numbers, quartile in jcr
    ]


def local_rows():
    path = store.DATA / "venue-rankings.csv"
    if not path.is_file():
        return []
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as file:
        for item in csv.DictReader(file):
            values = {key: (item.get(key) or "").strip() for key in (
                "system", "venue", "issn", "rank", "year", "category", "url"
            )}
            if is_legacy_cas(values):
                continue
            system, title, number, rank, year, category, url = values.values()
            pattern = {"JCR": r"Q[1-4]", "CAS": r"[1-4]区"}.get(system, "")
            if not pattern or not re.fullmatch(pattern, rank) or not re.fullmatch(r"20\d{2}", year):
                continue
            numbers = [part for part in re.split(r"[;|]", number) if issn_key(part)]
            if (title or numbers) and category and public_link(url):
                rows.append((system, title, numbers, rank, int(year), category, url, "journal", ""))
    return rows


def annotate_rankings(records):
    if not records:
        return
    by_name, by_issn = defaultdict(list), defaultdict(list)
    for row in [*local_rows(), *bundled_rows()]:
        system, title, numbers, rank, year, category, url, kind, short = row
        entry = {
            "system": system, "venue": title or short, "rank": rank, "year": year,
            "category": category, "url": url, "kind": kind,
        }
        issns = {issn_key(value) for value in numbers}
        for number in sorted(issns):
            by_issn[number].append((entry, issns))
        names = set(venue_names(title))
        if short and len(venue_key(short)) >= 3:
            names.add(venue_key(short))
        for name in names - {""}:
            by_name[name].append((entry, issns))

    for record in records:
        record["rankings"] = []
        if record.get("publication_status") != "verified":
            continue
        kind = record.get("venue_kind")
        if kind in {"preprint", "repository"} or (record.get("doi") or "").startswith("10.48550/arxiv."):
            continue
        input_issns = {key for value in record.get("issns") or [] if (key := issn_key(value))}
        venue = record.get("venue") or ""
        channel_entries = []
        for number in sorted(input_issns):
            channel_entries.extend(by_issn.get(number, []))
        for name in dict.fromkeys(venue_names(venue)):
            channel_entries.extend(by_name.get(name, []))
        matched = defaultdict(list)
        for entry, issns in channel_entries:
            entry_kind = entry["kind"]
            if kind in {"journal", "conference"} and kind != entry_kind:
                continue
            if entry_kind == "conference" and NON_MAIN_TRACK.search(venue):
                continue
            if input_issns and issns and not input_issns.intersection(issns):
                continue
            if entry not in matched[entry["system"]]:
                matched[entry["system"]].append(entry)
        for system in ("CCF", "JCR", "CAS"):
            entries = matched[system]
            if not entries:
                continue
            if system == "CCF" and len({entry["venue"] for entry in entries}) > 1:
                continue
            latest = max(entry["year"] for entry in entries)
            current = [entry for entry in entries if entry["year"] == latest]
            # Category-specific exports take priority over the publisher's summary quartile.
            if system == "JCR" and any(entry["url"] != IEEE_SOURCE for entry in current):
                current = [entry for entry in current if entry["url"] != IEEE_SOURCE]
            record["rankings"].extend(current)
        if venue_key(venue) in PVLDB_NAMES and not NON_MAIN_TRACK.search(record["title"]):
            conferences = by_name["vldb"]
            vldb = next((entry for entry, _ in conferences if entry["kind"] == "conference"), None)
            if vldb:
                record["rankings"].append({
                    **vldb, "association": "VLDB 关联", "association_url": PVLDB_SOURCE,
                })
