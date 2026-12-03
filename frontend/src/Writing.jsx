import RevisionHistory from './RevisionHistory';
import LatexEditor from './LatexEditor';
import OutlineComparison from './OutlineComparison';
import React, { useEffect, useRef, useState } from 'react';

function SourceOutline({ paper, insert, busy }) {
  const sections = paper.sections || [];
  if (!sections.length) return <p className="muted small">此 PDF 尚未识别出章节标题。</p>;
  return <details className="source-outline"><summary>范文章节结构（{sections.length}）</summary>
    <ol>{sections.map((section, index) => <li key={index}>{section.title} <small>第 {section.page} 页</small></li>)}</ol>
    <button disabled={busy} onClick={() => insert('\n' + sections.map(section => `## ${section.title}`).join('\n\n') + '\n')}>在光标处插入此大纲</button>
  </details>;
}

export default function Writing({ papers, api, send }) {
  const [projects, setProjects] = useState([]);
  const [project, setProject] = useState(null);
  const [title, setTitle] = useState('');
  const [outline, setOutline] = useState("general");
  const [ids, setIds] = useState([]);
  const [draft, setDraft] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const editor = useRef(null);
  useEffect(() => { api('/writing').then(setProjects).catch(e => setError(e.message)); }, [api]);
  function select(item) {
    setProject(item);
    setDraft(localStorage.getItem(`pia-writing:${item.id}:${item.revision}`) ?? item.content);
  }
  function edit(value) {
    setDraft(value);
    localStorage.setItem(`pia-writing:${project.id}:${project.revision}`, value);
  }
  async function run(action) {
    setBusy(true); setError('');
    try { await action(); } catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  function insert(text) {
    const { selectionStart, selectionEnd } = editor.current;
    edit(draft.slice(0, selectionStart) + text + draft.slice(selectionEnd));
    requestAnimationFrame(() => { editor.current.focus(); editor.current.setSelectionRange(selectionStart + text.length, selectionStart + text.length); });
  }
  async function save() {
    const data = await api(`/writing/${project.id}`, { ...send({ content: draft, revision: project.revision }), method: 'PUT' });
    localStorage.removeItem(`pia-writing:${project.id}:${project.revision}`);
    setProject({ ...project, content: draft, revision: data.revision });
  }
  async function changeSource(paperId, included) {
    const data = await api(`/writing/${project.id}/sources/${paperId}`, {
      ...send({included}), method: 'PUT',
    });
    setProject(current => ({...current, paper_ids:data.paper_ids, sources:data.sources}));
  }
  function download() {
    const url = URL.createObjectURL(new Blob([draft], { type: 'text/markdown;charset=utf-8' }));
    const link = document.createElement('a'); link.href = url; link.download = `${project.title}.md`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return <><div className="intro"><h1>{project?.title || '写作项目'}</h1></div>{error && <p role="alert">{error}</p>}
    {!project ? <div className="library-grid"><section className="card"><h2>我的项目</h2>{!projects.length && <p>创建项目后，可以在这里继续写作。</p>}{projects.map(p => <button key={p.id} className="paper-row" disabled={busy} onClick={() => run(async () => select(await api(`/writing/${p.id}`)))}>{p.title}</button>)}</section>
    <form className="card" onSubmit={e => { e.preventDefault(); run(async () => { const p = await api('/writing', send({ title, outline, paper_ids: ids })); setProjects(items => [p, ...items]); select(p); }); }}><h2>新建项目</h2><label className="field">项目名称<input required minLength={2} maxLength={300} value={title} onChange={e => setTitle(e.target.value)} /></label><label className="field">起始大纲<select value={outline} onChange={e => setOutline(e.target.value)}><option value="general">通用研究论文</option><option value="empirical">实验研究</option><option value="blank">空白大纲</option></select></label><fieldset><legend>参考论文</legend>{papers.map(p => <label className="check-row" key={p.id}><input type="checkbox" checked={ids.includes(p.id)} onChange={e => setIds(e.target.checked ? [...ids, p.id] : ids.filter(id => id !== p.id))}/>{p.title}</label>)}</fieldset><button className="button primary" disabled={busy}>创建项目</button></form></div> : <div className="writing-layout"><OutlineComparison key={project.id} sources={project.sources} insert={insert} busy={busy} /><section className="card"><div className="selection-actions"><button disabled={busy} onClick={() => setProject(null)}>项目列表</button><button disabled={busy || draft === project.content} onClick={() => run(save)}>保存版本</button><button onClick={download}>导出 Markdown</button></div><p className="muted small" role="status">{draft === project.content ? `已保存 · 版本 ${project.revision}` : '本机草稿 · 尚未保存为版本'}</p><textarea aria-label="章节草稿" ref={editor} disabled={busy} value={draft} maxLength={500000} onChange={e => edit(e.target.value)} /><RevisionHistory key={`${project.id}:${project.revision}`} project={project} api={api} restore={edit} /></section>
    <aside className="card"><h2>参考材料</h2><details><summary>管理参考论文</summary>
      {papers.flatMap(p => p.versions || [p]).map(p => <label key={p.id} className="check-row"><input type="checkbox" disabled={busy} checked={project.paper_ids.includes(p.id)} onChange={e => run(() => changeSource(p.id, e.target.checked))} />{p.title} {p.arxiv_id || ''}</label>)}
    </details>{!project.sources.length && <p>此项目未选择参考论文。</p>}{project.sources.map(({paper, note, annotations}) => <details key={paper.id} open><summary>{paper.title}</summary><a href={`#library/${paper.id}`} target="_blank" rel="noreferrer">打开原文</a><SourceOutline paper={paper} insert={insert} busy={busy} />{[...(note?.text ? [{note:note.text,page:note.page}] : []), ...annotations].map((a,i) => <article key={i}>{a.quote && <blockquote>{a.quote}</blockquote>}<p>{a.note}</p><button disabled={busy} onClick={() => insert(`\n${a.quote ? `> ${a.quote}\n` : ''}${a.note || ''}\n（${paper.title}${a.page ? `，PDF 第 ${a.page} 页` : ''}） [@pia${paper.id}]\n`)}>插入{a.page ? `第 ${a.page} 页` : ''}材料</button></article>)}</details>)}</aside><LatexEditor key={project.id} project={project} draft={draft} api={api} send={send} /></div>}
  </>;
}
