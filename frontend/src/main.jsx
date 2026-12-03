import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowDownToLine, ArrowRight, ArrowUpRight, BookOpen, BookOpenText,
  Check, ChevronRight, CircleHelp, Compass, FileText, Layers3, LibraryBig,
  LoaderCircle, PanelTop, Play, Search, Upload, X,
} from "lucide-react";
import "./style.css";
const PdfSurface = React.lazy(() => import("./PdfSurface"));
import Writing from "./Writing";
import ModelSettings from "./ModelSettings";

const stages = [
  ["plan", "任务规划"], ["search", "文献检索"], ["read", "全文导入"],
  ["analyze", "跨论文分析"], ["review", "证据核验"], ["write", "报告生成"],
];
const statusLabel = { queued: "排队中", running: "运行中", complete: "已完成", interrupted: "已中断", failed: "失败" };
const searchOrders = [
  ["relevance", "相关度"], ["year", "发表时间（最新）"],
  ["citations", "被引量（最高）"], ["fulltext", "全文可用性"],
];
const sampleTopic = "对比 LDPTrace 与 RetraSyn 的方法设计、隐私保证和实验设置";

async function api(path, options) {
  const response = await fetch("/api" + path, options);
  const data = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map((entry) => entry.msg).join(" / ") : data.detail;
    throw new Error(detail || "请求失败，请重试。");
  }
  return data;
}

const send = (body) => ({
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

async function readSearchStream(params, signal, onResults) {
  const response = await fetch("/api/discover/stream?" + params, { signal });
  if (!response.ok) {
    const error = await response.json();
    throw new Error(typeof error.detail === "string" ? error.detail : "检索请求失败。");
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let completed = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done }).replace(/\r\n/g, "\n");
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) !== -1) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        if (!block.startsWith("event: results\n")) continue;
        const payload = JSON.parse(block.split("\n").filter((line) => line.startsWith("data: "))
          .map((line) => line.slice(6)).join("\n"));
        onResults(payload);
        completed ||= payload.done;
      }
      if (done) break;
    }
    if (!completed) throw new Error("检索连接中断，已返回的结果可继续查看，请重新搜索或加载这一页。");
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
const pdfUrl = (id, page = 1) => `/api/papers/${id}/pdf#page=${page}`;
const external = { target: "_blank", rel: "noreferrer" };

function ErrorText({ error }) {
  return error && <div className="error" role="alert">{error}</div>;
}

function PaperMeta({ paper }) {
  const verification = paper.publication_status;
  const hints = {
    pending: "正在核对发表信息…", preprint: "预印本", repository: "发表渠道待核验",
    unverified: "发表信息待核验", conflict: "书目信息有冲突",
  };
  return <span className="meta-line">
    {paper.year && (!verification || verification === "verified") && <span>{paper.year}</span>}
    {paper.venue && <span title={paper.publication_source}>{paper.venue}</span>}
    {hints[verification] && <span>{hints[verification]}</span>}
    {paper.pages && <span>{paper.pages} 页</span>}
    {paper.doi && <a href={`https://doi.org/${encodeURI(paper.doi)}`} {...external}>DOI <ArrowUpRight size={12} /></a>}
    {!paper.doi && <span>{paper.source}</span>}
  </span>;
}

function SourceSelect({ value, onChange, scholarEnabled }) {
  return <label>检索平台<select value={value} onChange={(e) => onChange(e.target.value)}>
    <option value="openalex">OpenAlex / Crossref</option>
    <option value="scholar" disabled={!scholarEnabled}>
      {scholarEnabled ? "Google 学术" : "Google 学术（待配置 SerpApi）"}
    </option>
  </select></label>;
}

function OrderSelect({ value, onChange, label = "结果排序" }) {
  return <label>{label}<select value={value} onChange={(e) => onChange(e.target.value)}>
    {searchOrders.map(([key, name]) => <option value={key} key={key}>{name}</option>)}
  </select></label>;
}

function sortedPapers(items, order) {
  const field = { year: "year", citations: "citations" }[order];
  const priority = (item) => item.arxiv_id ? 2 : item.pdf_url ? 1 : 0;
  return items.map((paper, index) => ({ ...paper, relevance_rank: paper.relevance_rank ?? index })).sort((a, b) => {
    const primary = field ? (b[field] ?? -1) - (a[field] ?? -1)
      : order === "fulltext" ? priority(b) - priority(a) : 0;
    return primary || a.relevance_rank - b.relevance_rank;
  });
}

function CandidateTitle({ paper }) {
  return paper.url ? <a href={paper.url} {...external}>{paper.title} <ArrowUpRight size={13} /></a> : paper.title;
}

function CandidateLinks({ paper }) {
  const pdf = paper.pdf_url || (paper.arxiv_id && `https://arxiv.org/pdf/${paper.arxiv_id}`);
  return <div className="candidate-links">
    <PaperMeta paper={paper} />
    {paper.doi && <span>{paper.source}</span>}
    <span>{Number.isInteger(paper.citations) ? `被引 ${paper.citations}` : "被引量未知"}</span>
    {paper.repository_url && paper.venue_kind !== "preprint" && <a className="text-button" href={paper.repository_url}
      title={paper.repository_name || undefined} {...external}>仓库副本 <ArrowUpRight size={12} /></a>}
    {pdf && <a className="text-button" href={pdf} {...external}>查看 PDF <ArrowUpRight size={12} /></a>}
  </div>;
}

function useVenueRankUpdates(papers) {
  const [updates, setUpdates] = useState({});
  useEffect(() => {
    if (papers.length === 0) setUpdates({});
  }, [papers.length]);
  const pending = [...new Set(papers.flatMap((paper) => {
    const lookup = paper.easy_scholar;
    return lookup && (updates[lookup.key] || lookup).status === "pending" ? [lookup.key] : [];
  }))].slice(0, 60).join(",");
  useEffect(() => {
    if (!pending) return;
    const params = new URLSearchParams();
    for (const key of pending.split(",")) params.append("key", key);
    let alive = true;
    let timer;
    async function refresh() {
      const latest = await api("/venue-rankings?" + params).catch(() => null);
      if (!alive) return;
      if (latest) setUpdates((current) => ({ ...current, ...latest }));
      timer = setTimeout(refresh, latest ? 1400 : 4000);
    }
    // Keep rendering local ranks while uncached publications are queried in the background.
    timer = setTimeout(refresh, 700);
    return () => { alive = false; clearTimeout(timer); };
  }, [pending]);
  return updates;
}

function VenueRanks({ paper, updates }) {
  const local = paper.rankings || [];
  const scheduled = paper.easy_scholar;
  const lookup = scheduled?.status === "pending" ? updates[scheduled.key] || scheduled : scheduled;
  const entries = [...local, ...(lookup?.rankings || []).filter((entry) => !local.some((item) => item.system === entry.system))];
  const kind = paper.easy_scholar?.kind || paper.venue_kind || entries.find((entry) => !entry.association)?.kind;
  const names = { CCF: "CCF", JCR: "JCR", CAS: "中科院", IF: "IF" };
  const systems = kind === "conference" ? ["CCF"] : ["CCF", "JCR", "CAS", "IF"];
  if (paper.publication_status !== "verified") return null;
  const missing = systems.filter((system) => system !== "IF" && !entries.some((entry) => entry.system === system));
  return <div className="venue-ranks" aria-label="发表渠道分级">
    {systems.flatMap((system) => entries.filter((entry) => entry.system === system).map((item) => <a
        className={`rank-badge ${system.toLowerCase()}`}
        key={`${system}-${item.year}-${item.category}-${item.rank}`}
        href={item.url} {...external} title={[item.venue, item.provider, item.year, item.category].filter(Boolean).join(" · ")}
      >{system === "CAS"
          ? `中科院${item.category.replace(/^(?:中科院)?升级版\s*[·:：]?\s*/, "").trim()} ${item.rank.replace("区", " 区")}`
          : `${names[system]} ${item.rank}`}
        {item.association && <span>· {item.association}</span>}
      </a>))}
    {lookup?.status === "pending" ? <span className="rank-badge missing">正在查询分级…</span>
      : lookup?.status === "unavailable" ? <span className="rank-badge missing" title="easyScholar 暂不可用">分级服务暂不可用</span>
      : missing.length > 0 && <span className="rank-badge missing" title="已接入的数据中没有该项记录">
        {missing.map((system) => names[system]).join(" / ")} 暂无记录
      </span>}
  </div>;
}

function sameCandidate(a, b) {
  const av = a.publication_status === "verified" && (a.doi || a.url);
  const bv = b.publication_status === "verified" && (b.doi || b.url);
  if (av && bv) return av === bv;
  if (a.identity_title !== b.identity_title) return false;
  const authors = (paper) => (paper.authors || []).map((author) => (
    author.normalize("NFKC").toLowerCase().match(/[\p{L}\p{N}]+/gu) || []
  )).filter((words) => words.length >= 2).map((words) => words.sort().join(" "));
  const left = authors(a), right = authors(b);
  return !left.length || !right.length || left.some((author) => right.includes(author));
}

function mergeCandidatePages(previous, next) {
  const identities = new Map();
  const merged = [];
  for (const paper of [...previous, ...next]) {
    const keys = paper.merge_keys || [];
    const matches = [...new Set(keys.flatMap((key) => identities.get(key) || []))].filter((item) => sameCandidate(item, paper));
    const match = matches.length === 1 ? matches[0] : undefined;
    const entry = match || { ...paper };
    if (!match) merged.push(entry);
    else {
      const currentFormal = entry.publication_status === "verified";
      const nextFormal = paper.publication_status === "verified";
      const matchedQueries = [...new Set([...(entry.matched_queries || []), ...(paper.matched_queries || [])])];
      const mergeKeys = [...new Set([...(entry.merge_keys || []), ...keys])];
      const links = {
        arxiv_id: paper.arxiv_id || entry.arxiv_id,
        repository_doi: entry.repository_doi || paper.repository_doi,
        repository_name: entry.repository_name || paper.repository_name,
        repository_url: entry.repository_url || paper.repository_url,
      };
      if (nextFormal && (!currentFormal || (paper.publication_source && !entry.publication_source))) {
        const relevance = entry.relevance_rank;
        const pdf = paper.pdf_url || entry.pdf_url;
        Object.assign(entry, paper, { relevance_rank: relevance, pdf_url: pdf, easy_scholar: paper.easy_scholar });
      } else if (currentFormal === nextFormal && entry.venue === paper.venue) {
        if (!entry.rankings?.length) entry.rankings = paper.rankings;
        if (entry.easy_scholar?.status !== "ready") entry.easy_scholar = paper.easy_scholar || entry.easy_scholar;
      }
      entry.pdf_url ||= paper.pdf_url;
      Object.assign(entry, links, { matched_queries: matchedQueries, merge_keys: mergeKeys });
    }
    for (const key of entry.merge_keys || []) {
      const indexed = identities.get(key) || [];
      if (!indexed.includes(entry)) identities.set(key, [...indexed, entry]);
    }
  }
  return merged;
}

function ScholarLink({ query, since, until }) {
  const params = new URLSearchParams({ q: query });
  if (since) params.set("as_ylo", since);
  if (until) params.set("as_yhi", until);
  const url = `https://scholar.google.com/scholar?${params}`;
  return query.trim().length >= 2 && <a className="text-button scholar-link" href={url} {...external}>
    在 Google 学术搜索 <ArrowUpRight size={14} />
  </a>;
}

function EvidenceLink({ reference, onEvidence }) {
  return <button className="citation" type="button" onClick={() => onEvidence(reference)}>
    <FileText size={12} /> 第 {reference.page} 页 <ArrowUpRight size={12} />
  </button>;
}

function EvidenceDrawer({ reference, close, papers }) {
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    api(`/evidence/${reference.id}`).then((data) => active && setDetail(data)).catch((e) => active && setError(e.message));
    const escape = (event) => { if (event.key === "Escape") close(); };
    window.addEventListener("keydown", escape);
    return () => { active = false; window.removeEventListener("keydown", escape); };
  }, [reference.id, close]);
  return <div className="overlay" onClick={close}>
    <aside className="drawer" role="dialog" aria-modal="true" aria-label="原文证据" onClick={(e) => e.stopPropagation()}>
      <div className="between">
        <h2>原文证据</h2><button className="icon-button" aria-label="关闭" onClick={close} autoFocus><X size={20} /></button>
      </div>
      <h3>{papers.find((paper) => paper.id === reference.paper_id)?.title || "论文全文"}</h3>
      <div className="muted">{reference.section} · PDF 第 {reference.page} 页</div>
      <blockquote>{reference.quote}</blockquote>
      <a className="button primary" href={pdfUrl(reference.paper_id, reference.page)} {...external}>
        打开 PDF 第 {reference.page} 页 <ArrowUpRight size={16} />
      </a>
      <h3>段落上下文</h3>
      <ErrorText error={error} />
      <p className="context">{detail?.text || (!error && "正在加载原文…")}</p>
    </aside>
  </div>;
}

function Report({ job, onEvidence }) {
  const { result } = job;
  const [order, setOrder] = useState(result.sort || "relevance");
  const candidates = sortedPapers(result.candidates, order);
  const rankingUpdates = useVenueRankUpdates(result.candidates);
  return <section className="card report">
    <div className="between report-head">
      <div><div className="eyebrow">RESEARCH REPORT</div><h2>{result.topic}</h2></div>
      <a className="button secondary" href={`/api/jobs/${job.id}/report.md`} download><ArrowDownToLine size={15} /> 导出 Markdown</a>
    </div>
    <div className="report-stats">
      <span><b>{result.papers.length}</b> 篇全文</span>
      <span><b>{result.review.located}</b> 处原文定位</span>
      <span>{result.mode === "model" ? "模型分析" : "原文摘录"}</span>
    </div>
    {result.coverage.map((note) => <p className="muted" key={note}>{note}</p>)}
    {result.papers.length > 0 && <>
      <h3>论文对比矩阵</h3>
      <p className="muted small">每格显示该维度检索到的原文片段，点击页码查看上下文。</p>
      <div className="table-scroll">
        <table className="matrix">
          <thead><tr><th>对比维度</th>{result.papers.map((paper) => <th key={paper.id}>{paper.title}</th>)}</tr></thead>
          <tbody>{result.matrix.map((row) => <tr key={row.dimension}>
            <th scope="row">{row.dimension}</th>
            {row.cells.map(({ paper_id, reference }) => <td key={paper_id}>{reference
              ? <><p>{reference.quote}</p><EvidenceLink reference={reference} onEvidence={onEvidence} /></>
              : <span className="muted">证据不足</span>}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
    </>}
    {result.summary.length > 0 && <section className="analysis">
      <h3>综合分析</h3>
      <p className="muted small">核验已定位原文片段，结论的支持程度需要结合论文上下文判断。</p>
      {result.summary.map((claim, index) => <article key={index}>
        <span className="tag">{claim.kind}</span><p>{claim.text}</p>
        {claim.references.map((ref, index) => <EvidenceLink key={index} reference={ref} onEvidence={onEvidence} />)}
      </article>)}
    </section>}
    {result.papers.length > 0 && <details className="compact-details">
      <summary>参考文献与版本</summary>
      {result.papers.map((paper) => <div className="source-item" key={paper.id}>
        <b>{paper.title}</b><PaperMeta paper={paper} />
        {paper.fulltext_source && <a className="text-button" href={paper.fulltext_source} {...external}>
          {paper.arxiv_id} 全文版本 <ArrowUpRight size={14} />
        </a>}
      </div>)}
    </details>}
    <details className="compact-details" open={result.papers.length === 0 || undefined}>
      <summary>检索计划与候选记录</summary>
      <p className="muted">{result.plan.queries.join(" / ")}</p>
      {candidates.length > 0 && <div className="result-toolbar">
        <span className="muted">{candidates.length} 条候选</span>
        <OrderSelect value={order} onChange={setOrder} label="候选排序" />
      </div>}
      {candidates.map((paper) => <div className="source-item" key={paper.relevance_rank}>
        <CandidateTitle paper={paper} /><CandidateLinks paper={paper} />
        <VenueRanks paper={paper} updates={rankingUpdates} />
        {paper.matched_queries?.length > 0 && <p className="muted small">{paper.matched_queries.join(" / ")}</p>}
      </div>)}
    </details>
  </section>;
}

function Research({ papers, jobs, refresh, modelEnabled, scholarEnabled, onEvidence, selected, setSelected }) {
  const [topic, setTopic] = useState("");
  const [mode, setMode] = useState("discover");
  const [keywords, setKeywords] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [source, setSource] = useState("openalex");
  const [order, setOrder] = useState("relevance");
  const [ids, setIds] = useState([]);
  const [useModel, setUseModel] = useState(false);
  const [job, setJob] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const active = selected === job?.id ? job : null;
  const waiting = active?.status === "running" || active?.status === "queued";
  useEffect(() => {
    if (!selected) return;
    let live = true;
    let timer;
    async function update() {
      try {
        const item = await api(`/jobs/${selected}`);
        if (!live) return;
        setJob(item);
        if (["queued", "running"].includes(item.status)) timer = setTimeout(update, 900);
        else refresh();
      } catch (e) {
        if (live) setError(e.message);
      }
    }
    update();
    return () => { live = false; clearTimeout(timer); };
  }, [selected, refresh]);

  async function loadSample() {
    setBusy("demo"); setError("");
    try {
      const sample = await api("/papers/demo", { method: "POST" });
      const catalog = await api("/papers");
      setIds(sample.map((paper) => catalog.find((entry) => (
        entry.versions.some((version) => version.id === paper.id)
      ))?.id || paper.id));
      setMode("library");
      setTopic(sampleTopic);
      await refresh();
    } catch (e) {
      setError(e.message);
      refresh();
    } finally {
      setBusy("");
    }
  }

  async function submit(event) {
    event.preventDefault(); setBusy("submit"); setError("");
    try {
      const created = await api("/jobs", send({
        topic, use_model: useModel, paper_ids: mode === "library" ? ids : [],
        keywords: mode === "discover" ? keywords.trim() || null : null,
        since: mode === "discover" && since ? Number(since) : null,
        until: mode === "discover" && until ? Number(until) : null,
        source: mode === "discover" ? source : "openalex",
        sort: order,
      }));
      setSelected(created.id);
      setJob({ ...created, request: { topic }, events: [] });
      refresh();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }

  async function retry() {
    setError(""); setBusy("resume");
    try {
      await api(`/jobs/${active.id}/resume`, { method: "POST" });
      setJob({ ...active, status: "queued", error: null });
      setSelected(null);
      requestAnimationFrame(() => setSelected(active.id));
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }

  const latestEvents = Object.fromEntries((active?.events || []).map((event) => [event.stage, event]));
  return <>
    <div className="intro">
      <div className="eyebrow"><span className="line" /> PAPER INTELLIGENCE</div>
      <h1>科研工作台<span>.</span></h1>
      <p>从研究问题出发，检索论文、对照方法，生成能回到原文的调研报告。</p>
    </div>
    <div className="dashboard">
      <section className="card compose">
        <div className="card-heading"><span className="card-icon"><PanelTop size={20} /></span><h2>新建调研任务</h2></div>
        <form onSubmit={submit}>
          <label htmlFor="topic">研究问题</label>
          <textarea id="topic" value={topic} onChange={(event) => setTopic(event.target.value)} minLength={2} maxLength={600}
            placeholder="例如，比较局部差分隐私下的轨迹合成方法，关注各方法的隐私模型与实验指标。" required />
          <div className="field">
            <div className="field-label">论文来源</div>
            <div className="segmented" role="group" aria-label="论文来源">
              <button type="button" aria-pressed={mode === "discover"} onClick={() => setMode("discover")}><Search size={15} /> 在线检索</button>
              <button type="button" aria-pressed={mode === "library"} onClick={() => setMode("library")}><LibraryBig size={15} /> 使用馆藏</button>
            </div>
          </div>
          {mode === "discover" ? <><div className="filters">
            <label>检索关键词 <small>选填</small><input value={keywords} maxLength={240} onChange={(e) => setKeywords(e.target.value)} placeholder="如 trajectory synthesis" /></label>
            <label>起始年<input type="number" min="1800" max="2100" value={since} onChange={(e) => setSince(e.target.value)} placeholder="不限" /></label>
            <label>结束年<input type="number" min="1800" max="2100" value={until} onChange={(e) => setUntil(e.target.value)} placeholder="不限" /></label>
          </div><div className="search-options">
            <SourceSelect value={source} onChange={setSource} scholarEnabled={scholarEnabled} />
            <OrderSelect value={order} onChange={setOrder} label="候选及导入顺序" />
          </div></> : <div className="paper-select">
            {papers.length ? papers.map((paper) => <label key={paper.id}>
              <input type="checkbox" checked={ids.includes(paper.id)} disabled={ids.length >= 4 && !ids.includes(paper.id)}
                onChange={(e) => setIds(e.target.checked ? [...ids, paper.id] : ids.filter((id) => id !== paper.id))} />
              <span>{paper.title}</span>
            </label>) : <p className="muted">馆藏为空。可从「论文馆藏」导入 PDF，或加载示例。</p>}
          </div>}
          {modelEnabled && <label className="check-row"><input type="checkbox" checked={useModel} onChange={(e) => setUseModel(e.target.checked)} />
            使用模型规划和综合分析</label>}
          <ErrorText error={error} />
          <div className="form-actions">
            <button className="button primary" disabled={!!busy || (mode === "library" && !ids.length)} type="submit">
              {busy === "submit" ? <LoaderCircle size={17} className="spin" /> : <Play size={17} />} 开始调研
            </button>
            <button className="button quiet" type="button" disabled={!!busy} onClick={loadSample}>
              {busy === "demo" ? <LoaderCircle size={16} className="spin" /> : <BookOpen size={16} />} 加载轨迹隐私示例
            </button>
          </div>
        </form>
      </section>
      <aside className="right-stack">
        <section className="card pipeline">
          <div className="card-heading"><Layers3 size={20} /><h2>任务进度</h2></div>
          {active && <div className="active-task">{active.request.topic} <span className={`tag ${active.status}`}>{statusLabel[active.status]}</span></div>}
          <ol>
            {stages.map(([key, label]) => {
              const event = latestEvents[key];
              return <li key={key} className={event?.status || ""}>
                <span className="step-dot">{event?.status === "complete" ? <Check size={12} /> : event?.status === "running" && waiting ? <LoaderCircle size={12} className="spin" /> : null}</span>
                <span>{label}{event?.status === "complete" && ["search", "review"].includes(key) && <small>{event.message}</small>}</span>
              </li>;
            })}
          </ol>
          {active?.error && <><ErrorText error={active.error} />
            <button className="button secondary" disabled={busy === "resume"} onClick={retry}>续跑任务 <ArrowRight size={15} /></button></>}
        </section>
        {jobs.length > 0 && <section className="card recent">
          <div className="card-heading"><FileText size={19} /><h2>最近任务</h2></div>
          {jobs.map((item) => <button key={item.id} aria-current={selected === item.id ? "true" : undefined}
            className="job-link" onClick={() => { setError(""); setSelected(item.id); }}>
            <span>{item.topic}<small>{statusLabel[item.status]}</small></span><ChevronRight size={15} />
          </button>)}
        </section>}
      </aside>
    </div>
    {active?.result && <Report key={active.id} job={active} onEvidence={onEvidence} />}
    {active?.events?.length > 0 && <details className="card audit">
      <summary>任务运行记录 · {active.events.length} 条</summary>
      <ol>{active.events.map((event, index) => <li key={index}>
        <time>{new Date(event.created.replace(" ", "T") + "Z").toLocaleTimeString("zh-CN", { hour12: false })}</time>
        <span>{event.message}</span>
      </li>)}</ol>
    </details>}
  </>;
}

function Library({ papers, refresh, modelEnabled, onEvidence }) {
  const readPaperRoute = () => window.location.hash.match(/^#library\/([a-f0-9]{32})$/)?.[1] || null;
  const [picked, updatePicked] = useState(readPaperRoute);
  function setPicked(id) { window.location.hash = id ? `library/${id}` : "library"; updatePicked(id); }
  useEffect(() => {
    const change = () => updatePicked(readPaperRoute());
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  async function upload(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    setBusy(true); setError(""); setMessage("");
    try {
      const paper = await api("/papers/upload", { method: "POST", body: data });
      await refresh();
      form.reset();
      setPicked(paper.id);
      setMessage(`已加入馆藏 ${paper.title}`);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const family = papers.find((item) => item.versions.some((version) => version.id === picked));
  const paper = family?.versions.find((version) => version.id === picked);
  return <>
    <div className="intro"><div className="eyebrow"><span className="line" /> PAPER LIBRARY</div>
      <h1>论文馆藏<span>.</span></h1><p>导入 PDF，按章节浏览全文，为单篇论文提问。</p>
    </div>
    <section className="card library-tools">
      <div className="card-heading"><span className="card-icon"><Upload size={19} /></span><h2>导入论文</h2></div>
      <form onSubmit={upload} className="upload-form">
        <label>PDF 文件<input name="file" type="file" accept=".pdf,application/pdf" required /></label>
        <label>DOI <small>选填，将与注册元数据核对</small><input name="doi" placeholder="10.xxxx/..." maxLength={210} /></label>
        <button className="button primary" disabled={busy}>{busy ? <LoaderCircle className="spin" size={17} /> : <Upload size={17} />} 导入</button>
      </form>
      <ErrorText error={error} />{message && <p className="success" role="status">{message}</p>}
    </section>
    <div className="library-grid">
      <section className="card paper-list">
        <div className="between"><h2>已收录论文</h2><span className="tag">{papers.length} 篇</span></div>
        {papers.length ? papers.map((item) => <button className="paper-row" type="button" key={item.id}
          aria-current={family?.id === item.id ? "true" : undefined} onClick={() => setPicked(item.id)}>
          <FileText size={19} /><span><b>{item.title}</b><small>{[
            item.year, item.venue, `${item.pages} 页`,
            item.versions.length > 1 && `${item.versions.length} 个版本`,
          ].filter(Boolean).join(" · ")}</small></span><ChevronRight size={16} />
        </button>) : <p className="muted">已导入的论文将显示在这里。</p>}
      </section>
      {paper && <PaperReader key={paper.id} paper={paper} versions={family.versions} onVersion={setPicked} onClose={() => setPicked(null)}
        modelEnabled={modelEnabled} onEvidence={onEvidence} />}
    </div>
  </>;
}

function ReadingNotes({ paper, onPage }) {
  const [note, setNote] = useState(null);
  const [saved, setSaved] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    api(`/papers/${paper.id}/notes`).then((data) => {
      if (active) {
        let draft = null;
        try { draft = JSON.parse(localStorage.getItem(`pia-note-draft:${paper.id}`)); } catch { /* Use server copy if no valid draft. */ }
        setNote(draft && typeof draft.text === "string" ? draft : data); setSaved(data);
      }
    }).catch((e) => active && setError(e.message));
    return () => { active = false; };
  }, [paper.id]);
  const dirty = note && (note.text !== saved?.text || note.page !== saved?.page);
  const latest = React.useRef(note);
  latest.current = note;
  function editNote(value) {
    setNote(value); setError("");
    try { localStorage.setItem(`pia-note-draft:${paper.id}`, JSON.stringify(value)); }
    catch { setError("浏览器无法保存草稿，请点击保存笔记后再切换页面。"); }
  }
  useEffect(() => {
    if (!dirty || busy || error) return;
    const timer = setTimeout(() => save(), 700);
    return () => clearTimeout(timer);
  }, [note, saved, busy, error]);
  useEffect(() => {
    const warn = (event) => { event.preventDefault(); event.returnValue = ""; };
    if (dirty) window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  async function save(event) {
    event?.preventDefault(); setBusy(true); setError("");
    const snapshot = latest.current;
    try {
      const data = await api(`/papers/${paper.id}/notes`, { ...send({ text: snapshot.text, page: snapshot.page }), method: "PUT" });
      setSaved(data);
      if (latest.current?.text === snapshot.text && latest.current?.page === snapshot.page) {
        try { localStorage.removeItem(`pia-note-draft:${paper.id}`); } catch { /* Server copy is saved. */ }
      }
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  return <section className="question">
    <h3>阅读笔记</h3>
    <p className="muted small">笔记对应当前 PDF 版本，支持 Markdown 和 LaTeX。停止输入后自动保存；保存失败时可手动重试。</p>
    <ErrorText error={error} />
    {note && <form onSubmit={save}>
      <fieldset style={{ border: 0, padding: 0 }}>
        <label className="field">关联 PDF 页码（选填）<input type="number" min={1} max={paper.pages}
          value={note.page ?? ""} onChange={(e) => editNote({ ...note, page: e.target.value ? Number(e.target.value) : null })} /></label>
        <label className="field" htmlFor={`reading-note-${paper.id}`}>笔记内容</label><textarea id={`reading-note-${paper.id}`} aria-label="笔记内容" rows={8} maxLength={50000} value={note.text}
          placeholder="记录方法、疑问和实验启发……" onChange={(e) => editNote({ ...note, text: e.target.value })} />
        <button className="button primary" disabled={!dirty || busy} type="submit">{busy ? "保存中…" : "保存笔记"}</button>
      </fieldset>
      <p className="muted small" role="status">{busy ? "正在保存…" : dirty ? "等待保存…" : saved?.updated ? "笔记已保存" : "尚未记录笔记"}</p>
    </form>}
    {saved?.updated && <a className="button secondary" href={`/api/papers/${paper.id}/notes.md`} download>导出已保存笔记</a>}
    {note?.page && <button className="button secondary" onClick={() => onPage(note.page)}>查看关联页</button>}
  </section>;
}

function PaperReader({ paper, versions, onVersion, onClose, modelEnabled, onEvidence }) {
  const [readerPage, setReaderPage] = useState(() => {
    try { const value = Number(localStorage.getItem(`pia-reading-page:${paper.id}`)); return Math.max(1, Math.min(paper.pages, value || 1)); } catch { return 1; }
  });
  useEffect(() => { try { localStorage.setItem(`pia-reading-page:${paper.id}`, String(readerPage)); } catch { /* Reading remains available without storage. */ } }, [paper.id, readerPage]);
  const [readerScale, setReaderScale] = useState("fit");
  const [selection, setSelection] = useState(null);
  const [sideVisible, setSideVisible] = useState(true);
  const [annotations, setAnnotations] = useState([]);
  const [annotationNote, setAnnotationNote] = useState("");
  const [annotationBusy, setAnnotationBusy] = useState(false);
  const [panel, setPanel] = useState("chat");
  useEffect(() => {
    let live = true;
    api(`/papers/${paper.id}/annotations`).then(data => live && setAnnotations(data)).catch(e => live && setError(e.message));
    return () => { live = false; };
  }, [paper.id]);
  useEffect(() => { setSelection(null); setAnnotationNote(""); }, [readerPage]);
  async function mark(kind) {
    if (!selection || annotationBusy) return;
    setAnnotationBusy(true); setError("");
    try {
      const item = await api(`/papers/${paper.id}/annotations`, send({ ...selection, kind, note: annotationNote }));
      setAnnotations(items => [...items, item]); setSelection(null); setAnnotationNote(""); setPanel("annotations");
    } catch (e) { setError(e.message); }
    finally { setAnnotationBusy(false); }
  }
  async function removeMark(id) {
    try {
      await api(`/papers/${paper.id}/annotations/${id}`, { method: "DELETE" });
      setAnnotations(items => items.filter(item => item.id !== id));
    } catch (e) { setError(e.message); }
  }

  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState([]);
  const [chatReady, setChatReady] = useState(false);
  useEffect(() => {
    let live = true;
    api(`/papers/${paper.id}/chat`).then(data => { if (live) { setTurns(data); setChatReady(true); } }).catch(e => live && setError(e.message));
    return () => { live = false; };
  }, [paper.id]);
  const [useModel, setUseModel] = useState(modelEnabled);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function ask(event, action = "ask") {
    event?.preventDefault();
    if (busy || !chatReady) return;
    const text = action === "translate" ? "请翻译选中的原文。" : action === "explain" ? "请解释选中的原文，帮助我理解。" : question;
    setBusy(true); setError(""); setPanel("chat");
    try {
      const turn = await api(`/papers/${paper.id}/chat`, send({ question: text, use_model: useModel,
        action, selection: selection ? { quote: selection.quote, page: selection.page } : null }));
      setTurns(items => [...items, turn]); setQuestion("");
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  return <section className={`card reader reader-fullscreen ${sideVisible ? "" : "reader-focus"}`}>
    <div className="reader-toolbar"><button className="button secondary" onClick={onClose}>返回馆藏</button>
      <button disabled={readerPage <= 1} onClick={() => setReaderPage(readerPage - 1)}>上一页</button>
      <label className="reader-page-input"><input aria-label="页码" type="number" min={1} max={paper.pages} value={readerPage} onChange={e => { const value = Number(e.target.value); if (Number.isInteger(value) && value >= 1 && value <= paper.pages) setReaderPage(value); }} /> / {paper.pages}</label>
      <button disabled={readerPage >= paper.pages} onClick={() => setReaderPage(readerPage + 1)}>下一页</button>
      <select aria-label="阅读缩放" value={readerScale} onChange={e => setReaderScale(e.target.value === "fit" ? "fit" : Number(e.target.value))}><option value="fit">适应宽度</option>{[0.8, 1, 1.2, 1.5, 2].map(n => <option key={n} value={n}>{Math.round(n * 100)}%</option>)}</select>
      <select aria-label="章节导航" value="" onChange={e => e.target.value && setReaderPage(Number(e.target.value))}><option value="">章节导航</option>{paper.sections.map((section, i) => <option key={i} value={section.page}>{section.title}</option>)}</select>
      <button aria-pressed={!sideVisible} onClick={() => setSideVisible(!sideVisible)}>{sideVisible ? "专注阅读" : "显示助手"}</button>
      {versions.length > 1 && <select aria-label="论文版本" value={paper.id} onChange={e => onVersion(e.target.value)}>{versions.map(v => <option key={v.id} value={v.id}>{v.arxiv_id || "PDF"} · {v.pages} 页</option>)}</select>}
    </div>
    <h2>{paper.title}</h2><PaperMeta paper={paper} />
    {versions.length > 1 && <label className="field">全文版本
      <select value={paper.id} onChange={(event) => onVersion(event.target.value)}>
        {versions.map((version) => <option key={version.id} value={version.id}>
          {version.arxiv_id ? `arXiv ${version.arxiv_id}` : version.fulltext_source || version.doi || "PDF"}
          { ` · ${version.pages} 页` }
        </option>)}
      </select>
    </label>}
    {paper.authors.length > 0 && <p className="muted small">{paper.authors.join(" · ")}</p>}
    <a className="button secondary" href={pdfUrl(paper.id)} {...external}>阅读 PDF <ArrowUpRight size={15} /></a>
    {paper.sections.length > 0 && <details className="compact-details">
      <summary>章节定位</summary>
      <div className="section-list">{paper.sections.map((section, index) => <a key={index} href={pdfUrl(paper.id, section.page)} {...external}>
        {section.title}<span>第 {section.page} 页</span>
      </a>)}</div>
    </details>}
    <div className="reader-columns"><div className="reader-document"><React.Suspense fallback={<p>正在准备阅读器…</p>}><PdfSurface paperId={paper.id} page={readerPage} scale={readerScale} onSelection={setSelection} annotations={annotations}>
      {selection?.page === readerPage && <div role="toolbar" aria-label="选区操作" className="selection-palette" style={{ left: `clamp(0px, ${selection.rects[0].x * 100}%, max(0px, 100% - 220px))`, top: `${selection.rects[0].y * 100}%` }} onMouseUp={event => event.stopPropagation()} onMouseDown={event => event.preventDefault()}>
        <button disabled={annotationBusy} onClick={() => mark("underline")}>划线</button>
        <button onClick={() => { setSideVisible(true); requestAnimationFrame(() => document.getElementById("selection-note")?.focus()); }}>记笔记</button>
        <button disabled={!useModel || busy} title={useModel ? "翻译选区" : "请在模型设置中启用模型"} onClick={() => { setSideVisible(true); ask(null, "translate"); }}>翻译</button>
        <button aria-label="关闭选区操作" onClick={() => setSelection(null)}>×</button>
      </div>}
    </PdfSurface></React.Suspense></div>
    <aside className="reader-assistant">
    <div className="reader-tabs">{[["chat", "AI 问答"], ["annotations", "批注"], ["notes", "笔记"]].map(([key, title]) => <button key={key} aria-pressed={panel === key} onClick={() => setPanel(key)}>{title}</button>)}</div>
    {selection && <div className="reader-selection"><b>选中原文 · 第 {selection.page} 页</b><p>{selection.quote}</p>
      <label>批注内容<textarea id="selection-note" value={annotationNote} onChange={e => setAnnotationNote(e.target.value)} rows={2} maxLength={20000} placeholder="记录你的理解或疑问（选填）" /></label>
      <div className="selection-actions"><button disabled={annotationBusy} onClick={() => mark("highlight")}>高亮 / 保存笔记</button><button disabled={annotationBusy} onClick={() => mark("underline")}>划线</button>
      <button disabled={!modelEnabled || !useModel || busy} onClick={() => ask(null, "translate")}>翻译</button><button disabled={!modelEnabled || !useModel || busy} onClick={() => ask(null, "explain")}>解释</button><button onClick={() => { setQuestion("这段话是什么意思？"); setPanel("chat"); }}>追问</button><button onClick={() => setSelection(null)}>取消</button></div></div>}
    <div hidden={panel !== "notes"}><ReadingNotes key={paper.id} paper={paper} onPage={setReaderPage} /></div>
    {panel === "annotations" && <div className="annotation-list">{!annotations.length && <p className="muted">选中原文后添加第一条批注。</p>}{annotations.map(item => <article key={item.id}>
      <button onClick={() => setReaderPage(item.page)}>第 {item.page} 页 · 定位原文</button><blockquote>{item.quote}</blockquote>{item.note && <p>{item.note}</p>}<button onClick={() => removeMark(item.id)}>删除批注</button>
    </article>)}</div>}
    <div hidden={panel !== "chat"}>
    {!modelEnabled && <p className="muted small">当前为原文检索。请到“模型设置”配置模型以使用解释、翻译和 AI 回答。</p>}
    <div className="reading-conversation" aria-live="polite">{turns.map(turn => <article key={turn.id}>
      <p className="chat-question">{turn.question}</p>
      {turn.selection && <details><summary>所选原文 · 第 {turn.selection.page} 页</summary><blockquote>{turn.selection.quote}</blockquote></details>}
      <p className="chat-answer">{turn.answer}</p>
      {turn.references.filter(Boolean).map((ref, index) => <details key={index}><summary onClick={() => setReaderPage(ref.page)}>原文证据 · 第 {ref.page} 页</summary><blockquote>{ref.quote}</blockquote></details>)}
    </article>)}</div>
    <form className="question" onSubmit={ask}>
      <label htmlFor="question">向这篇论文提问</label>
      <input id="question" value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="如 privacy budget allocation" minLength={2} maxLength={600} required />
      {modelEnabled && <label className="check-row"><input type="checkbox" checked={useModel} onChange={(e) => setUseModel(e.target.checked)} /> 使用模型回答</label>}
      <button className="button primary" disabled={busy || !chatReady}>{busy ? <LoaderCircle className="spin" size={16} /> : <Search size={16} />} {busy ? "正在回答…" : useModel ? "发送" : "查找证据"}</button>
    </form>
    <ErrorText error={error} />
    </div></aside></div>
  </section>;
}

function Discovery({ papers, refresh, scholarEnabled }) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [source, setSource] = useState("openalex");
  const [order, setOrder] = useState("relevance");
  const [years, setYears] = useState({ since: "", until: "" });
  const rankingUpdates = useVenueRankUpdates(results?.items || []);
  const searchController = React.useRef(null);
  useEffect(() => () => searchController.current?.abort(), []);
  async function fetchPage(params, page, previous = null) {
    searchController.current?.abort();
    const controller = new AbortController();
    searchController.current = controller;
    const urlParams = new URLSearchParams({ ...params, page });
    if (params.source === "openalex") {
      for (const item of previous?.upstream_counts || []) urlParams.append("index", item.source);
    }
    try {
      await readSearchStream(urlParams, controller.signal, (next) => {
        if (searchController.current !== controller) return;
        setResults({
          ...next, params,
          items: previous ? mergeCandidatePages(previous.items, next.items) : next.items,
          upstream_counts: next.upstream_counts.length ? next.upstream_counts : previous?.upstream_counts || [],
        });
        setNotice((next.warnings || []).join(" "));
      });
    } catch (e) {
      if (e.name !== "AbortError" && searchController.current === controller) setError(e.message);
    } finally {
      if (searchController.current === controller) setBusy("");
    }
  }
  async function search(event) {
    event.preventDefault(); setBusy("search"); setError(""); setNotice(""); setResults(null);
    const params = { q: query, source };
    if (years.since) params.since = years.since;
    if (years.until) params.until = years.until;
    await fetchPage(params, 1);
  }
  async function loadMore() {
    setBusy("more"); setError(""); setNotice("");
    await fetchPage(results.params, results.next_page, results);
  }
  async function importPaper(candidate) {
    const identifier = candidate.arxiv_id;
    setBusy(identifier); setError(""); setNotice("");
    try {
      const paper = await api(`/papers/arxiv/${identifier}`, send({ title: candidate.title, authors: candidate.authors }));
      await refresh();
      setNotice(`已导入 ${paper.title}`);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }
  return <>
    <div className="intro"><div className="eyebrow"><span className="line" /> LITERATURE DISCOVERY</div>
      <h1>文献发现<span>.</span></h1><p>按主题或标题检索文献，并将可用的 arXiv 全文加入馆藏。</p>
    </div>
    <section className="card discovery-card">
      <form className="search-box" onSubmit={search}>
        <Search size={20} /><input aria-label="检索主题或标题" value={query} onChange={(e) => setQuery(e.target.value)} required minLength={2} maxLength={240} placeholder="如 locally differentially private trajectory synthesis" />
        <button className="button primary" disabled={!!busy && !["search", "more"].includes(busy)}>
          {["search", "more"].includes(busy) ? "重新搜索" : "搜索"}
        </button>
        <div className="discovery-options">
          <div className="search-options">
            <SourceSelect value={source} onChange={setSource} scholarEnabled={scholarEnabled} />
            <OrderSelect value={order} onChange={setOrder} />
          </div>
          <div className="discovery-years">
            <label>起始年<input type="number" min="1800" max="2100" value={years.since} placeholder="不限"
              onChange={(e) => setYears({ ...years, since: e.target.value })} /></label>
            <label>结束年<input type="number" min="1800" max="2100" value={years.until} placeholder="不限"
              onChange={(e) => setYears({ ...years, until: e.target.value })} /></label>
          </div>
          <ScholarLink query={query} {...years} />
        </div>
      </form>
      <ErrorText error={error} />{notice && <p className="success" role="status">{notice}</p>}
      {results && <div className="result-info">
        <p className="muted small result-count" aria-live="polite">
          已加载 {results.items.length} 条候选 · 排序范围为已加载结果
          {["search", "more"].includes(busy) && " · 继续检索与核验中…"}
        </p>
        {results.upstream_counts.some((item) => Number.isInteger(item.total)) && <details className="count-details">
          <summary>各检索式命中数（去重和筛选前）</summary>
          <ul>{results.upstream_counts.map((item) => <li className="muted small" key={item.query}>
            {item.query} · {item.source} · {Number.isInteger(item.total) ? item.total.toLocaleString() : "未知"}
          </li>)}</ul>
        </details>}
      </div>}
      {results?.done && results.items.length === 0 && <p className="muted">当前页没有匹配记录。</p>}
      {results && sortedPapers(results.items, order).map((paper) => {
        const imported = paper.arxiv_id && papers.find((item) => item.versions.some(version => version.arxiv_id?.split("v")[0] === paper.arxiv_id.split("v")[0]));
        return <article className="discovery-row" key={paper.relevance_rank}>
          <div><h3><CandidateTitle paper={paper} /></h3>
            <CandidateLinks paper={paper} /><p className="muted small">{paper.authors.slice(0, 6).join(" · ")}</p>
            <VenueRanks paper={paper} updates={rankingUpdates} />
          </div>
          {imported ? <a className="button secondary" href={`#library/${imported.id}`}>在馆藏中阅读</a> : paper.arxiv_id && <button className="button secondary" disabled={!!busy} onClick={() => importPaper(paper)}>
            {busy === paper.arxiv_id ? <LoaderCircle className="spin" size={15} /> : null}
            {busy === paper.arxiv_id ? "正在入库…" : "导入 arXiv"}
          </button>}
        </article>;
      })}
      {results?.next_page && <div className="load-more">
        <button className="button secondary" disabled={!!busy} onClick={loadMore}>
          {busy === "more" && <LoaderCircle className="spin" size={16} />} 加载更多候选
        </button>
      </div>}
    </section>
  </>;
}

function App() {
  const routeView = () => {
    const name = window.location.hash.slice(1).split("/")[0];
    return ["research", "library", "discover", "writing", "settings"].includes(name) ? name : "discover";
  };
  const [view, updateView] = useState(routeView);
  const setView = (name) => { window.location.hash = name; updateView(name); };
  useEffect(() => {
    const change = () => updateView(routeView());
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  const [papers, setPapers] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [modelEnabled, setModelEnabled] = useState(false);
  const [scholarEnabled, setScholarEnabled] = useState(false);
  const [online, setOnline] = useState(false);
  const [error, setError] = useState("");
  const [reference, setReference] = useState(null);
  const [selected, setSelected] = useState(null);
  const close = React.useCallback(() => setReference(null), []);
  const refresh = React.useCallback(async () => {
    try {
      const [status, loadedPapers, loadedJobs] = await Promise.all([api("/status"), api("/papers"), api("/jobs")]);
      setPapers(loadedPapers); setJobs(loadedJobs); setModelEnabled(status.model_enabled);
      setScholarEnabled(status.scholar_enabled);
      setOnline(true); setError("");
    } catch (e) {
      setOnline(false); setError(e.message);
    }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  const navigation = [
    ["research", "科研工作台", Compass], ["library", "论文馆藏", LibraryBig], ["discover", "文献发现", Search], ["writing", "论文写作", BookOpen], ["settings", "模型设置", CircleHelp],
  ];
  return <div className="shell">
    <aside className="sidebar" inert={reference ? true : undefined}>
      <button className="brand" onClick={() => setView("research")} aria-label="论文智库首页">
        <span className="brand-mark"><BookOpenText size={21} strokeWidth={1.7} /></span>
        <span><b>论文智库</b><small>PAPER INTELLIGENCE</small></span>
      </button>
      <nav aria-label="主导航">
        {navigation.map(([key, label, Icon]) => <button key={key} aria-current={view === key ? "page" : undefined} onClick={() => setView(key)}>
          <Icon size={18} strokeWidth={1.7} /><span>{label}</span>{view === key && <ChevronRight size={14} className="nav-arrow" />}
        </button>)}
      </nav>
      <div className="sidebar-foot"><span className="server-dot" data-online={online} />{online ? "本地工作区" : "服务未连接"}</div>
    </aside>
    <div className="workspace" inert={reference ? true : undefined}>
      <header className="topbar">
        <span>论文智库 <ChevronRight size={13} /> <b>{navigation.find(([key]) => view === key)[1]}</b></span>
        <span className="mode-indicator" title="可在项目环境中配置兼容模型服务">
          <CircleHelp size={14} /> {modelEnabled ? "模型可用" : "原文摘录模式"}
        </span>
      </header>
      <main>
        <ErrorText error={error} />
        {view === "research" && <Research {...{ papers, jobs, refresh, modelEnabled, scholarEnabled, selected, setSelected }} onEvidence={setReference} />}
        {view === "library" && <Library {...{ papers, refresh, modelEnabled }} onEvidence={setReference} />}
        {view === "discover" && <Discovery {...{ papers, refresh, scholarEnabled }} />}
        {view === "writing" && <Writing papers={papers} api={api} send={send} />}
        {view === "settings" && <ModelSettings refresh={refresh} />}
      </main>
    </div>
    {reference && <EvidenceDrawer key={reference.id} reference={reference} close={close}
      papers={papers.flatMap((paper) => paper.versions)} />}
  </div>;
}

createRoot(document.getElementById("root")).render(<App />);
