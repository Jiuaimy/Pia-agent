import json
import re
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import easyscholar, models, writing
from .discovery import stream_discovery
from .library import evidence_record, import_preprint, insert_paper
from .publications import verify_publications
from .research import answer_question, model_enabled, run_job
from .rankings import annotate_rankings
from .sources import (
    MAX_PDF, SAMPLE_IDS, ScholarUnavailable, SearchOrder, SearchSource,
    discover, discover_page, discovery_queries, scholar_enabled,
)
from .store import ROOT, database, distinct_paper_ids, get_job, get_paper, initialize, list_jobs, list_papers

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=600)]
Keyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=240)]
PaperId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
VenueLookupKey = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Year = Annotated[int, Field(ge=1800, le=2100)]


class ResearchRequest(BaseModel):
    topic: Title
    keywords: Keyword | None = None
    paper_ids: list[PaperId] = Field(default_factory=list, max_length=4)
    since: Year | None = None
    until: Year | None = None
    max_papers: int = Field(default=3, ge=1, le=4)
    use_model: bool = False
    source: SearchSource = "openalex"
    sort: SearchOrder = "relevance"

    @model_validator(mode="after")
    def check_years(self):
        if self.since and self.until and self.since > self.until:
            raise ValueError("起始年份不能晚于结束年份。")
        self.paper_ids = distinct_paper_ids(self.paper_ids)
        return self


class Question(BaseModel):
    question: Title
    paper_ids: list[PaperId] = Field(min_length=1, max_length=4)
    use_model: bool = False


class ReadingSelection(BaseModel):
    quote: str = Field(min_length=1, max_length=12000)
    page: int = Field(ge=1)


class ReadingQuestion(BaseModel):
    question: Title
    use_model: bool = False
    selection: ReadingSelection | None = None
    action: Literal["ask", "translate", "explain"] = "ask"


class CandidateIdentity(BaseModel):
    title: Title
    authors: list[Annotated[str, StringConstraints(max_length=300)]] = Field(default_factory=list, max_length=150)


class ReadingNote(BaseModel):
    text: str = Field(max_length=50000)
    page: int | None = Field(default=None, ge=1)


class SelectionRect(BaseModel):
    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)
    width: float = Field(gt=0, le=1, allow_inf_nan=False)
    height: float = Field(gt=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def bounds(self):
        if self.x + self.width > 1.001 or self.y + self.height > 1.001:
            raise ValueError("批注超出页面边界。")
        return self


class Annotation(BaseModel):
    page: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=20000)
    rects: list[SelectionRect] = Field(min_length=1, max_length=500)
    note: str = Field(default="", max_length=20000)
    kind: Literal["highlight", "underline"] = "highlight"




@asynccontextmanager
async def lifespan(_app):
    initialize()
    yield


app = FastAPI(title="Paper Intelligence Agent", lifespan=lifespan)
app.include_router(writing.router)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])


@app.exception_handler(ValueError)
async def invalid_input(_request, error):
    return Response(
        json.dumps({"detail": str(error)}, ensure_ascii=False),
        status_code=422, media_type="application/json"
    )


@app.exception_handler(httpx.HTTPError)
async def upstream_error(_request, _error):
    return Response(
        json.dumps({"detail": "外部服务请求失败，请稍后重试或检查服务配置。"}, ensure_ascii=False),
        status_code=502, media_type="application/json"
    )


@app.exception_handler(ScholarUnavailable)
async def scholar_error(_request, error):
    return Response(
        json.dumps({"detail": str(error)}, ensure_ascii=False),
        status_code=502 if scholar_enabled() else 422, media_type="application/json",
    )


def check_selection(paper_ids, use_model):
    if any(get_paper(paper_id) is None for paper_id in paper_ids):
        raise HTTPException(404, "馆藏中找不到所选论文。")
    if use_model and not model_enabled():
        raise HTTPException(422, "模型服务尚未配置。")


@app.get("/api/status")
def status():
    return {
        "model_enabled": model_enabled(), "scholar_enabled": scholar_enabled(),
        "easy_scholar_enabled": easyscholar.enabled(),
    }


@app.get("/api/settings/model")
def model_settings():
    return models.public_settings()


@app.put("/api/settings/model")
def save_model_settings(settings: models.ModelSettings):
    return models.save(settings)


@app.post("/api/settings/model/test")
def test_model_settings(settings: models.ModelSettings):
    return models.test_connection(settings)


@app.get("/api/papers")
def papers():
    return list_papers()


@app.get("/api/papers/{paper_id}/chat")
def reading_chat(paper_id: PaperId):
    if not get_paper(paper_id):
        raise HTTPException(404, "论文不存在。")
    with database() as conn:
        rows = conn.execute("SELECT id,question,result,created FROM reading_chats WHERE paper_id=? ORDER BY id DESC LIMIT 100", (paper_id,)).fetchall()
    return [{"id": row["id"], "question": row["question"], "created": row["created"], **json.loads(row["result"])} for row in reversed(rows)]


@app.post("/api/papers/{paper_id}/chat")
def reading_ask(paper_id: PaperId, request: ReadingQuestion):
    check_selection([paper_id], request.use_model)
    if request.action != "ask" and (not request.use_model or not request.selection):
        raise HTTPException(422, "翻译和解释需要选中原文，并启用已配置的模型。")
    history = [{"question": turn["question"], "answer": turn["answer"]} for turn in reading_chat(paper_id)[-6:]]
    result = answer_question(request.question, [paper_id], request.use_model, history,
                            request.selection.model_dump() if request.selection else None, request.action)
    result["selection"] = request.selection.model_dump() if request.selection else None
    result["action"] = request.action
    with database() as conn:
        cursor = conn.execute("INSERT INTO reading_chats(paper_id,question,result) VALUES (?,?,?)",
                              (paper_id, request.question, json.dumps(result, ensure_ascii=False)))
        identifier = cursor.lastrowid
    return {"id": identifier, "question": request.question, **result}


@app.get("/api/papers/{paper_id}/annotations")
def annotations(paper_id: PaperId):
    if not get_paper(paper_id):
        raise HTTPException(404, "论文不存在。")
    with database() as conn:
        return [{"id": row["id"], **json.loads(row["data"])} for row in conn.execute(
            "SELECT id, data FROM annotations WHERE paper_id=? ORDER BY rowid", (paper_id,))]


@app.post("/api/papers/{paper_id}/annotations")
def add_annotation(paper_id: PaperId, annotation: Annotation):
    paper = get_paper(paper_id)
    if not paper:
        raise HTTPException(404, "论文不存在。")
    if annotation.page > paper["pages"]:
        raise HTTPException(422, "批注页码超出 PDF 页数。")
    identifier = uuid4().hex
    data = annotation.model_dump()
    with database() as conn:
        conn.execute("INSERT INTO annotations(id,paper_id,data) VALUES (?,?,?)",
                     (identifier, paper_id, json.dumps(data, ensure_ascii=False)))
    return {"id": identifier, **data}


@app.delete("/api/papers/{paper_id}/annotations/{annotation_id}")
def delete_annotation(paper_id: PaperId, annotation_id: PaperId):
    with database() as conn:
        deleted = conn.execute("DELETE FROM annotations WHERE id=? AND paper_id=?", (annotation_id, paper_id))
        if not deleted.rowcount:
            raise HTTPException(404, "批注不存在。")
    return {"deleted": True}


@app.get("/api/papers/{paper_id}/notes")
def reading_note(paper_id: PaperId):
    if get_paper(paper_id) is None:
        raise HTTPException(404, "论文不存在。")
    with database() as conn:
        row = conn.execute("SELECT text, page, updated FROM reading_notes WHERE paper_id=?", (paper_id,)).fetchone()
    return dict(row) if row else {"text": "", "page": None, "updated": None}


@app.put("/api/papers/{paper_id}/notes")
def save_reading_note(paper_id: PaperId, note: ReadingNote):
    paper = get_paper(paper_id)
    if paper is None:
        raise HTTPException(404, "论文不存在。")
    if note.page is not None and note.page > paper["pages"]:
        raise HTTPException(422, "页码超出这份 PDF 的页数。")
    with database() as conn:
        conn.execute("""INSERT INTO reading_notes(paper_id, text, page) VALUES (?, ?, ?)
            ON CONFLICT(paper_id) DO UPDATE SET text=excluded.text, page=excluded.page,
            updated=CURRENT_TIMESTAMP""", (paper_id, note.text, note.page))
    return reading_note(paper_id)


@app.get("/api/papers/{paper_id}/notes.md")
def export_reading_note(paper_id: PaperId):
    note = reading_note(paper_id)
    paper = get_paper(paper_id)
    title = paper["title"].replace("\n", " ").replace("\r", " ")
    location = f"PDF 第 {note['page']} 页" if note["page"] else "全文笔记"
    content = f"# {title}\n\n{location}\n\n{note['text']}\n"
    return Response(content, media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": 'attachment; filename="reading-notes.md"',
    })


@app.post("/api/papers/upload")
def upload(file: Annotated[UploadFile, File()], doi: Annotated[str, Form(max_length=210)] = ""):
    return insert_paper(file.file.read(MAX_PDF + 1), file.filename or "paper.pdf", doi=doi.strip())


@app.post("/api/papers/arxiv/{identifier}")
def arxiv(identifier: str, candidate: CandidateIdentity | None = None):
    return import_preprint(identifier, expected=candidate.model_dump() if candidate else None)


@app.post("/api/papers/demo")
def demo():
    return [import_preprint(identifier) for identifier in SAMPLE_IDS]


@app.get("/api/papers/{paper_id}/pdf")
def pdf(paper_id: PaperId):
    with database() as conn:
        row = conn.execute("SELECT pdf FROM papers WHERE id=?", (paper_id,)).fetchone()
    if not row:
        raise HTTPException(404, "PDF 不存在。")
    return Response(row["pdf"], media_type="application/pdf", headers={
        "Content-Disposition": 'inline; filename="paper.pdf"',
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
    })


@app.get("/api/evidence/{evidence_id}")
def evidence(evidence_id: int):
    row = evidence_record(evidence_id)
    if not row:
        raise HTTPException(404, "证据不存在。")
    return row


@app.get("/api/discover")
def search(
    q: Annotated[Keyword, Query()], since: Year | None = None, until: Year | None = None,
    source: SearchSource = "openalex", sort: SearchOrder = "relevance",
):
    if since and until and since > until:
        raise ValueError("起始年份不能晚于结束年份。")
    candidates = discover(q, since, until, source, sort)
    easyscholar.attach_lookup(candidates)
    return candidates


@app.get("/api/discover/pages")
def search_page(
    q: Annotated[Keyword, Query()], since: Year | None = None, until: Year | None = None,
    source: SearchSource = "openalex", sort: SearchOrder = "relevance",
    page: Annotated[int, Query(ge=1, le=500)] = 1,
    index: Annotated[list[Literal["OpenAlex", "Crossref"]] | None, Query(max_length=3)] = None,
):
    if since and until and since > until:
        raise ValueError("起始年份不能晚于结束年份。")
    queries = discovery_queries(q)
    if index and len(index) != len(queries):
        raise ValueError("候选分页的检索来源和检索式数量不一致。")
    result = discover_page(queries, since, until, source, sort, page, index)
    easyscholar.attach_lookup(result["items"])
    return result


@app.get("/api/venue-rankings")
def venue_rankings(key: Annotated[list[VenueLookupKey], Query(min_length=1, max_length=80)]):
    return easyscholar.lookup_updates(list(dict.fromkeys(key)))


@app.get("/api/discover/stream")
def search_stream(
    q: Annotated[Keyword, Query()], since: Year | None = None, until: Year | None = None,
    source: SearchSource = "openalex", sort: SearchOrder = "relevance",
    page: Annotated[int, Query(ge=1, le=500)] = 1,
    index: Annotated[list[Literal["OpenAlex", "Crossref"]] | None, Query(max_length=3)] = None,
):
    if since and until and since > until:
        raise ValueError("起始年份不能晚于结束年份。")
    if source == "scholar" and not scholar_enabled():
        raise ScholarUnavailable("Google 学术尚未配置。")
    queries = discovery_queries(q)
    if index and len(index) != len(queries):
        raise ValueError("候选分页的检索来源和检索式数量不一致。")

    def events():
        for event, data in stream_discovery(queries, since, until, source, sort, page, index):
            yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


@app.post("/api/ask")
def ask(question: Question):
    check_selection(question.paper_ids, question.use_model)
    return answer_question(question.question, distinct_paper_ids(question.paper_ids), question.use_model)


@app.get("/api/jobs")
def jobs():
    return list_jobs()


@app.get("/api/jobs/{job_id}")
def job_detail(job_id: PaperId):
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, "任务不存在。")
    if job["result"]:
        candidates = job["result"].get("candidates", [])
        verify_publications(candidates)
        annotate_rankings(candidates)
        easyscholar.attach_lookup(candidates)
    return job


@app.post("/api/jobs", status_code=202)
def create_job(payload: ResearchRequest, background: BackgroundTasks):
    check_selection(payload.paper_ids, payload.use_model)
    if not payload.paper_ids and payload.source == "scholar" and not scholar_enabled():
        raise ScholarUnavailable("Google 学术需要在项目 .env 中配置 SERPAPI_API_KEY。")
    job_id = uuid4().hex
    with database() as conn:
        conn.execute("INSERT INTO jobs(id, request) VALUES (?, ?)", (job_id, payload.model_dump_json()))
    background.add_task(run_job, job_id)
    return {"id": job_id, "status": "queued"}


@app.post("/api/jobs/{job_id}/resume", status_code=202)
def resume(job_id: PaperId, background: BackgroundTasks):
    job = job_detail(job_id)
    check_selection(job["request"]["paper_ids"], job["request"]["use_model"])
    with database() as conn:
        updated = conn.execute(
            "UPDATE jobs SET status='queued', error=NULL WHERE id=? AND status IN ('failed', 'interrupted')",
            (job_id,)
        )
        if not updated.rowcount:
            raise HTTPException(409, "当前任务状态不能续跑。")
    background.add_task(run_job, job_id)
    return {"id": job_id, "status": "queued"}


def markdown_safe(text):
    text = " ".join(str(text).split())
    for char in ("\\", "<", ">", "[", "]", "|", "`", "*", "_", "$", "!", "~", "#", "&"):
        text = text.replace(char, "\\" + char)
    return text


@app.get("/api/jobs/{job_id}/report.md")
def export_report(job_id: PaperId, request: Request):
    result = job_detail(job_id)["result"]
    if result is None:
        raise HTTPException(409, "报告尚未生成。")
    paper_refs = {paper["id"]: index for index, paper in enumerate(result["papers"], 1)}
    origin = str(request.base_url).rstrip("/")

    def citation(ref):
        label = f"P{paper_refs[ref['paper_id']]} · PDF 第 {ref['page']} 页"
        return f"[{label}]({origin}/api/papers/{ref['paper_id']}/pdf#page={ref['page']})"

    lines = [f"# {markdown_safe(result['topic'])}", "", "## 证据范围", ""]
    lines += [f"- {markdown_safe(note)}" for note in result["coverage"]]
    lines += [
        f"- 检索式：{' / '.join(map(markdown_safe, result['plan']['queries']))}",
        f"- 全文 {len(result['papers'])} 篇，已定位 {result['review']['located']} 个对比单元格的原文片段。",
        "- 引文核验检查片段位置和文字，段落对结论的支持程度需结合上下文判断。",
        "", "## 论文对比矩阵", "",
    ]
    if paper_refs:
        lines += [
            "| 维度 | " + " | ".join(f"P{index}" for index in paper_refs.values()) + " |",
            "| --- | " + " | ".join("---" for _ in paper_refs) + " |",
        ]
        for row in result["matrix"]:
            cells = []
            for cell in row["cells"]:
                ref = cell["reference"]
                cells.append(f"{markdown_safe(ref['quote'])} {citation(ref)}" if ref else "证据不足")
            lines.append(f"| {row['dimension']} | " + " | ".join(cells) + " |")
    else:
        lines.append("本次没有取得可分析的全文。")
    if result["summary"]:
        lines += ["", "## 综合分析", ""]
        for claim in result["summary"]:
            lines.append(f"- **{claim['kind']}** {markdown_safe(claim['text'])}")
            lines += [f"  - {citation(ref)} {markdown_safe(ref['quote'])}" for ref in claim["references"]]
    lines += ["", "## 参考文献", ""]
    for paper in result["papers"]:
        number = paper_refs[paper["id"]]
        authors = ", ".join(paper["authors"])
        details = markdown_safe(" · ".join(filter(None, (authors, str(paper["year"] or ""), paper["venue"]))))
        lines.append(f"{number}. {markdown_safe(paper['title'])}. {details}")
        if paper["doi"]:
            lines.append(f"   DOI [{markdown_safe(paper['doi'])}](<{paper['url']}>)")
        if paper.get("fulltext_source"):
            lines.append(f"   [全文版本](<{paper['fulltext_source']}>)")
    if result["candidates"]:
        lines += ["", "## 检索候选", ""]
        status_labels = {"preprint": "预印本", "repository": "发表渠道待核验", "conflict": "书目信息有冲突"}
        for candidate in result["candidates"]:
            title = markdown_safe(candidate["title"])
            url = candidate.get("url")
            details = [
                markdown_safe(candidate.get("venue") or status_labels.get(candidate.get("publication_status"), "发表信息待核验")),
                candidate["source"], str(candidate["year"]) if candidate.get("venue") and candidate.get("year") else "",
                f"被引 {candidate['citations']}" if candidate.get("citations") is not None else "",
            ]
            label = f"[{title}](<{url}>)" if url else title
            lines.append(f"- {label} · {' · '.join(filter(None, details))}")
            if candidate.get("pdf_url"):
                lines.append(f"  [PDF](<{candidate['pdf_url']}>)")
            if candidate.get("matched_queries"):
                lines.append(f"  命中检索式 {' / '.join(map(markdown_safe, candidate['matched_queries']))}")
            for entry in easyscholar.combined_rankings(candidate):
                if entry["system"] == "CAS":
                    category = re.sub(r"^(?:中科院)?升级版\s*[·:：]?\s*", "", entry["category"]).strip()
                    year = f"（{entry['year']}）" if entry["year"] else ""
                    label = f"中科院{category} {entry['rank'].replace('区', ' 区')}{year}"
                else:
                    details = "，".join(filter(None, [entry.get("provider"), str(entry["year"] or ""), entry["category"]]))
                    label = f"{entry['system']} {entry['rank']}（{details}）"
                label = markdown_safe(label)
                lines.append(f"  [{label}](<{entry['url']}>)")
                if entry.get("association"):
                    lines.append(f"  [{entry['association']}](<{entry['association_url']}>)")
    return Response("\n".join(lines) + "\n", media_type="text/markdown", headers={
        "Content-Disposition": f'attachment; filename="pia-{job_id[:8]}.md"'
    })


if (ROOT / "frontend" / "dist").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "frontend" / "dist", html=True), name="web")
