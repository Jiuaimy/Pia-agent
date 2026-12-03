import React, { useEffect, useState } from 'react';

export default function ModelSettings({ refresh }) {
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    fetch('/api/settings/model').then(async r => { if (!r.ok) throw new Error('无法读取模型设置'); return r.json(); })
      .then(data => active && setForm({ ...data, api_key: '' })).catch(e => active && setError(e.message));
    return () => { active = false; };
  }, []);
  async function submit(test) {
    setBusy(test ? 'test' : 'save'); setMessage(''); setError('');
    try {
      const response = await fetch(`/api/settings/model${test ? '/test' : ''}`, {
        method: test ? 'POST' : 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ base_url: form.base_url, model: form.model, api_key: form.api_key }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(Array.isArray(result.detail) ? result.detail.map(x => x.msg).join(' / ') : result.detail || '请求失败');
      if (!test) { setForm({ ...result, api_key: '' }); await refresh(); }
      setMessage(test ? '连接成功。测试不会保存设置。' : '已保存，下一次问答直接使用此配置。');
    } catch (e) { setError(e.message); }
    finally { setBusy(''); }
  }
  return <><div className="intro"><div className="eyebrow">MODEL SETTINGS</div><h1>模型设置<span>.</span></h1><p>连接你自己的模型，辅助阅读与研究。</p></div>
    <section className="card" style={{ maxWidth: 720 }}><h2>兼容 Chat Completions 的服务</h2>
      <p className="muted">填写服务商提供的 API 基础地址和模型名称。测试连接会发起一次简短请求，可能产生少量用量。</p>
      {error && <p role="alert" className="error">{error}</p>}
      {form && <form onSubmit={e => { e.preventDefault(); submit(false); }}>
        <fieldset disabled={!!busy} style={{ border: 0, padding: 0 }}>
          <label className="field">API 基础地址<input type="url" required value={form.base_url} placeholder="https://your-provider.example/v1" onChange={e => setForm({ ...form, base_url: e.target.value })} /></label>
          <label className="field">模型名称<input required value={form.model} placeholder="服务商提供的模型 ID" onChange={e => setForm({ ...form, model: e.target.value })} /></label>
          <label className="field">API Key<input type="password" autoComplete="new-password" value={form.api_key} placeholder={form.has_key ? '已配置；留空保留原密钥' : '输入 API Key'} onChange={e => setForm({ ...form, api_key: e.target.value })} /></label>
          <div className="selection-actions"><button className="button secondary" type="button" onClick={() => submit(true)}>{busy === 'test' ? '正在测试…' : '测试连接'}</button><button className="button primary" type="submit">{busy === 'save' ? '保存中…' : '保存配置'}</button></div>
        </fieldset>
        <p className="muted small">密钥加密保存在本地数据目录，读取设置时不会返回密钥。仅用于当前本地工作区。</p>
      </form>}
      {message && <p role="status" className="success">{message}</p>}
    </section></>;
}
