import React, { useEffect, useState } from 'react';

const escapes = { '\\': '\\textbackslash{}', '~': '\\textasciitilde{}', '^': '\\textasciicircum{}' };
function prose(text) {
  return text.split(/(\$\$[\s\S]*?\$\$|\$[^$\n]+\$)/g).map((part, index) => index % 2 ? part : part.replace(/[\\{}&%$#_~^]/g, c => escapes[c] || `\\${c}`)).join('');
}
export function makeSource(draft, title) {
  const body = draft.replace(/<!--([\s\S]*?)-->/g, (_, comment) => comment.split('\n').map(line => `% ${line.trim()}`).join('\n')).split('\n').map((line, index) => {
    if (index === 0 && line === `# ${title}`) return '';
    if (line.startsWith('% ')) return line;
    const heading = /^(#{1,6})\s+(.+)$/.exec(line);
    if (heading) return `\\${['section','section','subsection','subsubsection','paragraph','subparagraph'][heading[1].length-1]}{${prose(heading[2])}}`;
    if (line.startsWith('> ')) return `\\begin{quote}${prose(line.slice(2))}\\end{quote}`;
    return prose(line);
  }).join('\n');
  return `\\documentclass[UTF8]{ctexart}\n\\usepackage{amsmath,amssymb}\n\\title{${prose(title)}}\n\\author{}\n\\date{}\n\\begin{document}\n\\maketitle\n${body}\n\\end{document}\n`;
}

export default function LatexEditor({ project, draft, api, send }) {
  const [document, setDocument] = useState(null);
  const [source, setSource] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [preview, setPreview] = useState(null);
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview.href); }, [preview]);
  async function compile() {
    const response = await fetch(`/api${url}/preview`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content: source }) });
    if (!response.ok) throw new Error((await response.json()).detail || '编译失败');
    setPreview({ href: URL.createObjectURL(await response.blob()), source });
  }
  const url = `/writing/${project.id}/latex`;
  async function run(action) {
    setBusy(true); setError('');
    try { await action(); } catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  function exportFile() {
    const href = URL.createObjectURL(new Blob([source], {type:'text/plain;charset=utf-8'}));
    const link = window.document.createElement('a'); link.href=href; link.download='main.tex'; link.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  }
  return <section className="card latex-workspace"><h2>LaTeX 源稿</h2>{error && <p role="alert">{error}</p>}
    {!document ? <button className="button secondary" disabled={busy} onClick={() => run(async () => {
      const item = await api(url); setSource(item.content ?? makeSource(draft, project.title)); setDocument(item);
    })}>打开源稿</button> : <><p className="muted small">{document.content === source ? `已保存 · 版本 ${document.revision}` : '源稿有未保存的修改'} · XeLaTeX</p>
      <div className={`tex-panes ${preview ? "with-preview" : ""}`}><textarea aria-label="LaTeX 源稿" spellCheck={false} value={source} maxLength={500000} disabled={busy} onChange={e => setSource(e.target.value)} />{preview && <div><p>{preview.source === source ? "当前源稿的 PDF" : "源稿已更改，请重新编译"}</p><iframe title="编译预览" src={preview.href} /></div>}</div>
      <div className="selection-actions"><button disabled={busy || source === document.content} onClick={() => run(async () => {
        const result = await api(url,{...send({content:source,revision:document.revision}),method:'PUT'}); setDocument({...result,content:source});
      })}>保存源稿</button><button disabled={busy} onClick={() => run(compile)}>编译预览</button><button onClick={exportFile}>导出 main.tex</button></div></>}
  </section>;
}
