"""Writing projects retain source links and revision history."""
import json
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED
from fastapi.responses import Response
from .bibliography import bibliography
from uuid import uuid4
from typing import Literal
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from . import store
from .latex import compile_preview

router = APIRouter(prefix="/api/writing")


class ProjectInput(BaseModel):
    title: str = Field(min_length=2, max_length=300)
    outline: Literal["general", "empirical", "blank"] = "empirical"
    paper_ids: list[str] = Field(default_factory=list, max_length=30)


class DraftInput(BaseModel):
    content: str = Field(max_length=500000)
    revision: int = Field(ge=0)


@router.get("")
def projects():
    with store.database() as conn:
        return [dict(row) for row in conn.execute('SELECT id,title,revision,updated FROM writing_projects ORDER BY updated DESC,rowid DESC')]


@router.post("")
def create_project(data: ProjectInput):
    papers = [store.get_paper(i) for i in dict.fromkeys(data.paper_ids)]
    if any(p is None for p in papers):
        raise HTTPException(404, "参考论文不存在。")
    title = data.title.strip()
    if len(title) < 2:
        raise HTTPException(422, "请填写项目名称。")
    identifier = uuid4().hex
    content = '\n\n'.join([f'# {title}', '## 研究问题\n\n<!-- 填写自己的研究目标 -->',
        '## 引言', '## 相关工作', '## 方法', '## 实验\n\n<!-- 填写真实实验设置和结果 -->', '## 结论']) + '\n'
    if data.outline == "general":
        content = f"# {title}\n\n## 研究问题\n\n## 背景与文献\n\n## 材料与分析\n\n## 讨论\n\n## 结论\n"
    elif data.outline == "blank":
        content = f"# {title}\n"
    with store.database() as conn:
        conn.execute('INSERT INTO writing_projects(id,title,paper_ids,content) VALUES(?,?,?,?)',
                     (identifier,title,json.dumps(list(dict.fromkeys(data.paper_ids))),content))
        conn.execute('INSERT INTO writing_revisions(project_id,revision,content) VALUES(?,0,?)',(identifier,content))
    return project(identifier)


@router.get('/{identifier}')
def project(identifier: str):
    with store.database() as conn:
        row = conn.execute('SELECT * FROM writing_projects WHERE id=?',(identifier,)).fetchone()
        if not row:
            raise HTTPException(404, '写作项目不存在。')
        result = dict(row)
        result['paper_ids'] = json.loads(result['paper_ids'])
        result['sources'] = []
        for paper_id in result['paper_ids']:
            paper = store.get_paper(paper_id)
            if not paper:
                continue
            note = conn.execute('SELECT text,page FROM reading_notes WHERE paper_id=?',(paper_id,)).fetchone()
            marks = [json.loads(mark['data']) for mark in conn.execute('SELECT data FROM annotations WHERE paper_id=? ORDER BY rowid',(paper_id,))]
            result['sources'].append({'paper':paper,'note':dict(note) if note else None,'annotations':marks})
    return result


class SourceChange(BaseModel):
    included: bool


@router.put('/{identifier}/sources/{paper_id}')
def change_source(identifier: str, paper_id: str, change: SourceChange):
    with store.database() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT paper_ids FROM writing_projects WHERE id=?', (identifier,)).fetchone()
        if not row:
            raise HTTPException(404, '项目不存在。')
        ids = json.loads(row['paper_ids'])
        if change.included and paper_id not in ids:
            if not conn.execute('SELECT 1 FROM papers WHERE id=?', (paper_id,)).fetchone():
                raise HTTPException(404, '馆藏中找不到这篇论文。')
            if len(ids) >= 30:
                raise HTTPException(422, '每个项目最多关联 30 篇论文。')
            ids.append(paper_id)
        if not change.included and paper_id in ids:
            ids.remove(paper_id)
        conn.execute('UPDATE writing_projects SET paper_ids=?,updated=CURRENT_TIMESTAMP WHERE id=?',
                     (json.dumps(ids), identifier))
    return project(identifier)


@router.put('/{identifier}')
def save_draft(identifier: str, data: DraftInput):
    with store.database() as conn:
        row = conn.execute('SELECT revision FROM writing_projects WHERE id=?',(identifier,)).fetchone()
        if not row:
            raise HTTPException(404, '写作项目不存在。')
        updated = conn.execute('UPDATE writing_projects SET content=?,revision=revision+1,updated=CURRENT_TIMESTAMP WHERE id=? AND revision=?',
                               (data.content,identifier,data.revision))
        if not updated.rowcount:
            raise HTTPException(409, '此草稿已在其他页面更新，请保留当前内容并重新加载项目。')
        conn.execute('INSERT INTO writing_revisions(project_id,revision,content) VALUES(?,?,?)',
                     (identifier,data.revision+1,data.content))
    return {'revision':data.revision+1}


@router.get('/{identifier}/revisions')
def revisions(identifier: str):
    project(identifier)
    with store.database() as conn:
        return [dict(row) for row in conn.execute('SELECT revision,created FROM writing_revisions WHERE project_id=? ORDER BY revision DESC',(identifier,))]


@router.get('/{identifier}/revisions/{revision}')
def revision(identifier: str, revision: int):
    with store.database() as conn:
        row = conn.execute('SELECT revision,content,created FROM writing_revisions WHERE project_id=? AND revision=?',(identifier,revision)).fetchone()
    if not row:
        raise HTTPException(404,'修订版本不存在。')
    return dict(row)


@router.get('/{identifier}/latex')
def latex_source(identifier: str):
    with store.database() as conn:
        if not conn.execute('SELECT 1 FROM writing_projects WHERE id=?', (identifier,)).fetchone():
            raise HTTPException(404, '项目不存在。')
        row = conn.execute('SELECT content, revision FROM writing_latex WHERE project_id=?', (identifier,)).fetchone()
        return dict(row) if row else {'content': None, 'revision': 0}


@router.put('/{identifier}/latex')
def save_latex(identifier: str, data: DraftInput):
    with store.database() as conn:
        if not conn.execute('SELECT 1 FROM writing_projects WHERE id=?', (identifier,)).fetchone():
            raise HTTPException(404, '项目不存在。')
        conn.execute('INSERT OR IGNORE INTO writing_latex(project_id,content,revision) VALUES(?,?,0)', (identifier, ''))
        changed = conn.execute('UPDATE writing_latex SET content=?, revision=revision+1 WHERE project_id=? AND revision=?',
                               (data.content, identifier, data.revision))
        if not changed.rowcount:
            raise HTTPException(409, '源稿已在其他窗口保存。请导出当前修改后重新打开。')
        return {'revision': data.revision + 1}


class PreviewInput(BaseModel):
    content: str = Field(min_length=1, max_length=500000)


@router.post('/{identifier}/latex/preview')
def preview_latex(identifier: str, data: PreviewInput):
    return compile_preview(data.content, bibliography(project(identifier)["sources"]))


@router.post('/{identifier}/latex/export')
def export_project(identifier: str, data: PreviewInput):
    bib = bibliography(project(identifier)['sources'])
    buffer = BytesIO()
    with ZipFile(buffer, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('main.tex', data.content)
        archive.writestr('references.bib', bib)
    return Response(buffer.getvalue(), media_type='application/zip', headers={
        'Content-Disposition': 'attachment; filename="manuscript.zip"',
    })
