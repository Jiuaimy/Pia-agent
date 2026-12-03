import React, { useState } from 'react';

export default function OutlineComparison({ sources, insert, busy }) {
  const [chosen, setChosen] = useState([]);
  if (sources.length < 2) return null;
  function toggle(item) {
    setChosen(items => items.some(old => old.key === item.key)
      ? items.filter(old => old.key !== item.key) : [...items, item]);
  }
  function move(index, delta) {
    setChosen(items => {
      const next = [...items];
      [next[index], next[index + delta]] = [next[index + delta], next[index]];
      return next;
    });
  }
  return <details className="card outline-comparison"><summary>比较范文结构 · {sources.length} 篇</summary>
    <div className="outline-columns">{sources.map(({paper}) => <section key={paper.id}>
      <h3>{paper.title}</h3>{!paper.sections?.length && <p>尚未识别到章节。</p>}
      {paper.sections?.map((section, index) => {
        const item = { ...section, key: `${paper.id}-${index}`, paperTitle: paper.title };
        return <label className="check-row" key={item.key}><input type="checkbox" checked={chosen.some(old => old.key === item.key)} onChange={() => toggle(item)} />
          <span>{section.title} <small>第 {section.page} 页</small></span></label>;
      })}</section>)}</div>
    {chosen.length > 0 && <><h3>我的章节顺序</h3><ol>{chosen.map((item, index) => <li key={item.key}>
      <span>{item.title}</span> <button disabled={!index} onClick={() => move(index,-1)}>上移</button> <button disabled={index === chosen.length-1} onClick={() => move(index,1)}>下移</button>
    </li>)}</ol><button className="button primary" disabled={busy} onClick={() => {
      insert('\n' + chosen.map(item => `## ${item.title}\n\n<!-- 结构参考：${(item.paperTitle || '').replaceAll('--','—')}，PDF 第 ${item.page} 页 -->`).join('\n\n') + '\n');
      setChosen([]);
    }}>插入所选章节</button></>}
  </details>;
}
