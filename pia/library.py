import hashlib
import json
import re
from itertools import pairwise
from pathlib import Path
from uuid import uuid4

import pymupdf

from .sources import MAX_PDF, normalize, open_preprint, resolve_doi
from .store import database, get_paper, list_papers

HEADING = re.compile(
    r"^(?:(?:[IVXLCDM]+|\d+(?:\.\d+)*|[A-Z])[.)]?\s+)?"
    r"(abstract|introduction|related work|preliminar(?:ies|y)|background|"
    r"problem (?:definition|formulation)|system (?:design|overview|model)|"
    r"(?:research )?method(?:s|ology)?|(?:framework|algorithm) overview|"
    r"(?:privacy|theoretical|complexity) (?:analysis|guarantees?)|"
    r"experiments?|experimental (?:evaluation|results|setup)|"
    r"(?:performance )?evaluation|datasets?|baselines?|competitors|(?:evaluation |utility )?metrics|"
    r"discussion|limitations?|conclusions?|"
    r"references|bibliography|摘要|引言|相关工作|方法|隐私分析|实验|结论|参考文献)"
    r"\s*[.:]?$",
    re.I,
)
CJK = re.compile(r"[\u3400-\u9fff]+")
INLINE_HEADING = re.compile(
    r"^((?:\d+(?:\.\d+)*\.?\s+)?(?:Abstract|Datasets?|Baselines?|Competitors|"
    r"Experimental (?:Settings|Results)|(?:Evaluation |Utility )?Metrics|Limitations?))"
    r"(?:(?<=Abstract)\s*[—–]|[.:])\s*(\S.*)$", re.I,
)
STOP = set(
    "a an and are as at about be by can do does for from how in into is it its of on or "
    "paper such that the their this to use used using was were what when where which who why with".split()
)


def terms(text):
    words = []
    for word in normalize(text).split():
        if CJK.fullmatch(word):
            words.extend(left + right for left, right in pairwise(word))
            if len(word) == 1:
                words.append(word)
        elif len(word) > 1 and word not in STOP:
            words.append(word)
    return words


def clean_text(text):
    return " ".join(text.replace("\u00ad", "").split())


def section_heading(line):
    match = HEADING.fullmatch(line)
    if match:
        return match[1].title()
    # shortcut: detect conventional numbered headings, use a layout parser for heterogeneous corpora.
    if re.fullmatch(r"(?:\d+(?:\.\d+)*\.?|[IVX]+\.|[A-Z]\.)\s+[A-Za-z][\w &:/()\-–]{2,65}", line):
        return line
    return None


def parse_pdf(pdf):
    if not pdf.startswith(b"%PDF-") or len(pdf) > MAX_PDF:
        raise ValueError("请选择 20 MiB 以内的 PDF 文件。")
    passages, sections = [], []
    section = "首页"
    try:
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            if doc.needs_pass or not 1 <= len(doc) <= 120:
                raise ValueError("支持 1–120 页、无需密码的 PDF。")
            meta = doc.metadata or {}
            for page in doc:
                for block in page.get_text("blocks", flags=pymupdf.TEXTFLAGS_BLOCKS | pymupdf.TEXT_DEHYPHENATE):
                    lines = [clean_text(line) for line in block[4].splitlines() if line.strip()]
                    pending = []
                    for line in lines:
                        inline = INLINE_HEADING.fullmatch(line)
                        heading = section_heading(inline[1] if inline else line)
                        if heading:
                            if pending:
                                passages.append((page.number + 1, section, " ".join(pending)))
                                pending = []
                            section = heading
                            sections.append({"title": section, "page": page.number + 1})
                            if inline:
                                pending.append(line)
                        else:
                            pending.append(line)
                    if pending:
                        passages.append((page.number + 1, section, " ".join(pending)))
            page_count = len(doc)
    except (pymupdf.FileDataError, RuntimeError) as error:
        raise ValueError("无法读取这份 PDF。") from error
    if sum(len(text) for _, _, text in passages) < 160:
        raise ValueError("PDF 未提取到足够的文字。请上传带文本层的版本。")
    chunks = []
    for page, section, text in passages:
        # Respect block and page boundaries while keeping long blocks searchable.
        while len(text) > 1300:
            split = text.rfind(" ", 650, 1300)
            split = split if split != -1 else 1300
            chunks.append((page, section, text[:split]))
            text = text[split:].lstrip()
        if len(text) >= 35:
            chunks.append((page, section, text))
    if not chunks:
        raise ValueError("PDF 未提取到可用于检索的段落。")
    return meta, page_count, sections, chunks


def insert_paper(pdf, filename, doi=None, metadata=None):
    pdf_meta, page_count, sections, chunks = parse_pdf(pdf)
    record = dict(metadata or {})
    first_page_text = " ".join(chunk for page, _, chunk in chunks if page == 1)
    if doi:
        record = resolve_doi(doi)
        first_page = normalize(f"{pdf_meta.get('title') or ''} {first_page_text}")
        if normalize(record["title"]) not in first_page:
            raise ValueError("DOI 已登记，但其标题未在 PDF 首页找到。请核对版本后上传。")
    identifier = record.get("arxiv_id")
    if identifier and record.get("fulltext_source") and "v" not in identifier:
        version = re.search(rf"arxiv:\s*({re.escape(identifier)}v\d+)\b", first_page_text, re.I)
        if version:
            record["arxiv_id"] = version[1].lower()
            record["fulltext_source"] = f"https://arxiv.org/pdf/{record['arxiv_id']}"
    fingerprint = hashlib.sha256(pdf).hexdigest()
    paper_id = uuid4().hex
    record = {
        "title": pdf_meta.get("title") or Path(filename).stem or "未命名论文",
        "authors": [pdf_meta["author"]] if pdf_meta.get("author") else [],
        "year": None, "venue": "", "source": "本地 PDF", "doi": None, "url": None,
        **record,
        "pages": page_count, "sections": sections,
    }
    with database() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id, metadata FROM papers WHERE fingerprint=?", (fingerprint,)
        ).fetchone()
        if existing:
            stored = json.loads(existing["metadata"])
            if doi and stored["doi"] not in (None, record["doi"]):
                raise ValueError("这份 PDF 已关联另一个 DOI。")
            if stored["doi"] is None and record["doi"]:
                stored = {**stored, **record}
            if record.get("fulltext_source"):
                stored.update(arxiv_id=record["arxiv_id"], fulltext_source=record["fulltext_source"])
            conn.execute(
                "UPDATE papers SET metadata=? WHERE id=?",
                (json.dumps(stored, ensure_ascii=False), existing["id"])
            )
            return {"id": existing["id"], **stored}
        conn.execute(
            "INSERT INTO papers(id, fingerprint, metadata, pdf) VALUES (?, ?, ?, ?)",
            (paper_id, fingerprint, json.dumps(record, ensure_ascii=False), pdf)
        )
        for page, section, text in chunks:
            cursor = conn.execute(
                "INSERT INTO evidence(paper_id, page, section, text) VALUES (?, ?, ?, ?)",
                (paper_id, page, section, text)
            )
            conn.execute(
                "INSERT INTO passages(rowid, terms) VALUES (?, ?)",
                (cursor.lastrowid, " ".join(terms(text)))
            )
    return {"id": paper_id, **record}


def import_preprint(identifier, expected=None):
    from .publications import authors_match
    from .sources import PRIVTRACE_PUBLICATION

    def validate(metadata):
        if not expected:
            return
        title = normalize(expected["title"])
        actual = normalize(metadata["title"])
        official = normalize(PRIVTRACE_PUBLICATION["title"])
        known_alias = (identifier.split("v")[0] == PRIVTRACE_PUBLICATION["arxiv_id"]
                       and title == official and actual == official.removesuffix("s"))
        if (title != actual and not known_alias) or not authors_match(
            expected.get("authors") or [], metadata.get("authors") or []
        ):
            raise ValueError("arXiv 记录的标题或作者与候选论文不一致，已取消导入。")

    if "v" in identifier.lower():
        for family in list_papers():
            for paper in family["versions"]:
                if paper.get("arxiv_id") == identifier.lower() and paper.get("fulltext_source"):
                    validate(paper)
                    return paper
    pdf, metadata = open_preprint(identifier)
    validate(metadata)
    return insert_paper(pdf, f"{identifier}.pdf", metadata=metadata)


def retrieve(query, paper_id, limit=5, sections=()):
    tokens = list(dict.fromkeys(terms(query)))[:40]
    if not tokens:
        return []
    expression = " OR ".join(f'"{token}"' for token in tokens)
    # Retrieve within each paper so a longer paper cannot crowd out competing evidence.
    with database() as conn:
        rows = conn.execute("""
            SELECT e.*, bm25(passages) AS score FROM passages
            JOIN evidence e ON e.id=passages.rowid
            WHERE passages MATCH ? AND e.paper_id=?
              AND lower(e.section) NOT IN ('references', 'bibliography', '参考文献')
            ORDER BY score, e.id LIMIT 120
        """, (expression, paper_id)).fetchall()
    candidates = sorted(rows, key=lambda row: (
        -any(needle in row["section"].lower() for needle in sections), row["score"], row["id"]
    ))
    return [{key: row[key] for key in ("id", "paper_id", "page", "section", "text")} for row in candidates[:limit]]


def evidence_record(evidence_id):
    with database() as conn:
        row = conn.execute("SELECT * FROM evidence WHERE id=?", (evidence_id,)).fetchone()
    return dict(row) if row else None


def paper_or_raise(paper_id):
    paper = get_paper(paper_id)
    if not paper:
        raise ValueError("馆藏中找不到所选论文。")
    return paper
