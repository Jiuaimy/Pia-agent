import React, { useEffect, useRef, useState } from 'react';
import { getDocument, GlobalWorkerOptions, TextLayer } from 'pdfjs-dist';
import worker from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
import 'pdfjs-dist/web/pdf_viewer.css';
GlobalWorkerOptions.workerSrc = worker;

export default function PdfSurface({ paperId, page, scale, onSelection, children, annotations = [] }) {
  const host = useRef(null);
  const canvas = useRef(null);
  const text = useRef(null);
  const [pdf, setPdf] = useState(null);
  const [availableWidth, setAvailableWidth] = useState(800);
  useEffect(() => {
    const parent = host.current.parentElement;
    const observer = new ResizeObserver(entries => setAvailableWidth(Math.max(260, entries[0].contentRect.width - 56)));
    observer.observe(parent);
    return () => observer.disconnect();
  }, []);
  const [error, setError] = useState('');
  useEffect(() => {
    const task = getDocument({ url: `/api/papers/${paperId}/pdf` });
    let live = true;
    setPdf(null); setError('');
    task.promise.then(doc => { if (live) setPdf(doc); }).catch(e => { if (live) setError(e.message); });
    return () => { live = false; task.destroy(); };
  }, [paperId]);
  useEffect(() => {
    if (!pdf) return;
    let live = true, rendering, layer;
    (async () => {
      const sheet = await pdf.getPage(page);
      if (!live) return;
      const actualScale = scale === 'fit' ? Math.min(2, availableWidth / sheet.getViewport({ scale: 1 }).width) : scale;
      const viewport = sheet.getViewport({ scale: actualScale });
      const ratio = window.devicePixelRatio || 1;
      const node = canvas.current;
      node.width = Math.floor(viewport.width * ratio);
      node.height = Math.floor(viewport.height * ratio);
      node.style.width = `${viewport.width}px`;
      node.style.height = `${viewport.height}px`;
      host.current.style.width = `${viewport.width}px`;
      host.current.style.height = `${viewport.height}px`;
      host.current.style.setProperty('--scale-factor', actualScale);
      host.current.style.setProperty('--total-scale-factor', actualScale);
      text.current.replaceChildren();
      rendering = sheet.render({ canvasContext: node.getContext('2d'), viewport, transform: [ratio, 0, 0, ratio, 0, 0] });
      await rendering.promise;
      if (!live) return;
      layer = new TextLayer({ textContentSource: await sheet.getTextContent(), container: text.current, viewport });
      await layer.render();
    })().catch(e => { if (live && e.name !== 'RenderingCancelledException') setError(e.message); });
    return () => { live = false; rendering?.cancel(); layer?.cancel(); };
  }, [pdf, page, scale, availableWidth]);
  function select() {
    const selection = window.getSelection();
    if (!selection?.rangeCount || !host.current.contains(selection.anchorNode) || !host.current.contains(selection.focusNode)) return;
    const quote = selection.toString().trim();
    if (!quote) { onSelection(null); return; }
    const bounds = host.current.getBoundingClientRect();
    const rects = [...selection.getRangeAt(0).getClientRects()].map(r => ({
      x: Math.max(0, (r.left - bounds.left) / bounds.width), y: Math.max(0, (r.top - bounds.top) / bounds.height),
      width: Math.min(r.right, bounds.right) / bounds.width - Math.max(r.left, bounds.left) / bounds.width, height: Math.min(r.bottom, bounds.bottom) / bounds.height - Math.max(r.top, bounds.top) / bounds.height,
    })).filter(r => r.width > 0 && r.height > 0);
    if (!rects.length) return;
    onSelection({ quote, page, rects });
  }
  return <>{error && <p role="alert">PDF 加载失败：{error}</p>}{!pdf && !error && <p>正在加载论文…</p>}
    <div className="pdf-sheet" ref={host} onMouseUp={select}><canvas ref={canvas} /><div className="textLayer" ref={text} />
      <div className="annotation-layer">{annotations.filter(a => a.page === page).flatMap(a => a.rects.map((r, i) =>
        <span key={`${a.id}-${i}`} className={`pdf-mark ${a.kind}`} style={{ left: `${r.x * 100}%`, top: `${r.y * 100}%`, width: `${r.width * 100}%`, height: `${r.height * 100}%` }} />))}</div>{children}</div>
  </>;
}
