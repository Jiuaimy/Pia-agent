import React, { useState } from 'react';

export default function RevisionHistory({project, api, restore}) {
  const [versions, setVersions] = useState([]);
  const [selected, setSelected] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function load(path, update) {
    setBusy(true); setError('');
    try { update(await api(`/writing/${project.id}/revisions${path}`)); }
    catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  return <details onToggle={event => { if(event.currentTarget.open) load('',setVersions); }}><summary>草稿版本记录</summary>
    {error && <p role="alert">{error}</p>}
    <select aria-label="查看历史版本" disabled={busy} value={selected?.revision ?? ''} onChange={event=>load(`/${event.target.value}`,setSelected)}>
      <option disabled value="">选择版本</option>{versions.map(v=><option key={v.revision} value={v.revision}>版本 {v.revision} · {v.created} UTC</option>)}
    </select>{selected && <><pre className="revision-text">{selected.content}</pre><button type="button" onClick={()=>restore(selected.content)}>用此版本替换当前草稿</button></>}
  </details>;
}
