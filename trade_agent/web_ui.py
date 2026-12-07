"""Lightweight local Web review dashboard using Python's built-in http.server."""

from __future__ import annotations

import json
import re
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .pipeline import TradePipeline

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Trade Lead Agent · 外贸获客审核台</title>
  <style>
    :root {
      --bg: #f4f6f9;
      --card: #ffffff;
      --text: #1e293b;
      --muted: #64748b;
      --border: #e2e8f0;
      --primary: #2563eb;
      --primary-hover: #1d4ed8;
      --success: #16a34a;
      --warn: #d97706;
      --danger: #dc2626;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    header {
      background: #0f172a;
      color: #fff;
      padding: 14px 24px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
    }
    header h1 { margin: 0; font-size: 18px; font-weight: 600; }
    .header-actions { display: flex; gap: 8px; flex-wrap: wrap; }
    .container { max-width: 1240px; margin: 20px auto; padding: 0 18px; }
    .stats-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
      gap: 12px;
      margin-bottom: 18px;
    }
    .stat-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px 16px;
    }
    .stat-label { font-size: 12px; color: var(--muted); }
    .stat-val { font-size: 24px; font-weight: 700; margin-top: 4px; }
    .tabs { display: flex; gap: 8px; margin-bottom: 16px; border-bottom: 1px solid var(--border); padding-bottom: 10px; }
    .tab-btn {
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--text);
      padding: 8px 14px;
      border-radius: 8px;
      cursor: pointer;
      font-size: 14px;
      font-weight: 500;
    }
    .tab-btn.active { background: var(--primary); color: #fff; border-color: var(--primary); }
    .panel { display: none; }
    .panel.active { display: block; }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
      margin-bottom: 14px;
    }
    .btn {
      border: 1px solid var(--border);
      background: #fff;
      color: var(--text);
      padding: 7px 13px;
      border-radius: 7px;
      cursor: pointer;
      font-size: 13px;
      font-weight: 500;
    }
    .btn:hover { background: #f8fafc; }
    .btn-primary { background: var(--primary); color: #fff; border-color: var(--primary); }
    .btn-primary:hover { background: var(--primary-hover); }
    .btn-success { background: var(--success); color: #fff; border-color: var(--success); }
    .btn-danger { background: #fff; color: var(--danger); border-color: #fecaca; }
    .btn:disabled { opacity: 0.55; cursor: not-allowed; }
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 600;
      background: #e2e8f0;
      color: #334155;
    }
    .badge-high { background: #dcfce7; color: #166534; }
    .badge-mid { background: #fef3c7; color: #92400e; }
    .badge-replied { background: #dbeafe; color: #1e40af; }
    .row { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }
    .col-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
    @media (max-width: 860px) { .col-2 { grid-template-columns: 1fr; } }
    label { display: block; font-size: 12px; color: var(--muted); margin: 8px 0 4px; }
    input, textarea, select {
      width: 100%;
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: 7px;
      font-size: 13px;
      font-family: inherit;
    }
    textarea { min-height: 170px; resize: vertical; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 10px 8px; border-bottom: 1px solid var(--border); vertical-align: top; }
    th { color: var(--muted); font-weight: 600; background: #f8fafc; }
    .toast {
      position: fixed;
      right: 20px;
      bottom: 20px;
      background: #0f172a;
      color: #fff;
      padding: 10px 16px;
      border-radius: 8px;
      font-size: 13px;
      display: none;
      max-width: 420px;
      z-index: 999;
      box-shadow: 0 6px 20px rgba(0,0,0,0.2);
    }
    .muted { color: var(--muted); font-size: 12px; }
    .msg-box { border-left: 3px solid var(--border); padding: 8px 12px; margin: 8px 0; background: #f8fafc; border-radius: 0 6px 6px 0; }
    .msg-box.inbound { border-left-color: var(--success); background: #f0fdf4; }
    .msg-box.outbound { border-left-color: var(--primary); }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>Trade Lead Agent · 外贸获客与 Gmail 审核台</h1>
      <div id="config-status" class="muted" style="color:#cbd5e1;">加载配置中...</div>
    </div>
    <div class="header-actions">
      <button class="btn" onclick="runEnrich()">抓取官网并 AI 评估 (20条)</button>
      <button class="btn" onclick="runSyncReplies()">同步 Gmail 客户回复</button>
      <button class="btn" onclick="runFollowups()">生成到期跟进草稿</button>
      <button class="btn btn-primary" onclick="refreshAll()">刷新数据</button>
    </div>
  </header>

  <div class="container">
    <div class="stats-grid" id="stats-grid"></div>

    <div class="tabs">
      <button class="tab-btn active" onclick="switchTab('drafts', this)">待人工确认草稿</button>
      <button class="tab-btn" onclick="switchTab('leads', this)">潜在客户库</button>
      <button class="tab-btn" onclick="switchTab('discover', this)">Google Maps 搜索发现</button>
    </div>

    <div id="panel-drafts" class="panel active">
      <div class="row" style="margin-bottom:12px;">
        <select id="draft-status-filter" style="width:180px;" onchange="loadDrafts()">
          <option value="pending_review">待审核 (pending_review)</option>
          <option value="sent">已发送 (sent)</option>
          <option value="discarded">已丢弃 (discarded)</option>
        </select>
      </div>
      <div id="drafts-list"></div>
    </div>

    <div id="panel-leads" class="panel">
      <div class="card row">
        <input id="lead-search" placeholder="搜索公司名 / 行业 / 邮箱..." style="max-width:260px;" />
        <select id="lead-stage" style="max-width:170px;">
          <option value="">全部阶段</option>
          <option value="new">new (新发现)</option>
          <option value="enriched">enriched (已抓官网)</option>
          <option value="qualified">qualified (高匹配)</option>
          <option value="draft_ready">draft_ready (待审草稿)</option>
          <option value="contacted">contacted (已联系)</option>
          <option value="followup_due">followup_due (待跟进)</option>
          <option value="replied">replied (已回复)</option>
          <option value="disqualified">disqualified (低匹配)</option>
        </select>
        <input id="lead-min-score" type="number" placeholder="最低匹配分 (如 60)" style="max-width:160px;" />
        <button class="btn btn-primary" onclick="loadLeads()">筛选</button>
      </div>
      <div class="card" style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>企业名称 / 官网</th>
              <th>类型 & 匹配度</th>
              <th>商务邮箱</th>
              <th>阶段</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody id="leads-tbody"></tbody>
        </table>
      </div>
      <div id="lead-detail-card" class="card" style="display:none;"></div>
    </div>

    <div id="panel-discover" class="panel">
      <div class="card" style="max-width:640px;">
        <h3 style="margin-top:0;">通过 Serper.dev Google Maps 搜索全球客户</h3>
        <label>搜索关键词（建议英文或当地语言，如 LED lighting distributor / hardware importer）</label>
        <input id="disc-query" placeholder="LED lighting distributor" />
        <label>目标地区 / 国家（如 Germany / Texas USA / Melbourne Australia）</label>
        <input id="disc-location" placeholder="Germany" />
        <div class="col-2">
          <div>
            <label>国家代码 gl（可选，如 de / us / gb）</label>
            <input id="disc-gl" placeholder="de" />
          </div>
          <div>
            <label>翻页数量 pages（1-5）</label>
            <input id="disc-pages" type="number" value="1" min="1" max="5" />
          </div>
        </div>
        <div style="margin-top:14px;">
          <button class="btn btn-primary" onclick="runDiscover()">开始搜索并入库</button>
        </div>
      </div>
    </div>
  </div>

  <div id="toast" class="toast"></div>

  <script>
    function showToast(msg, ms = 3600) {
      const el = document.getElementById('toast');
      el.textContent = msg;
      el.style.display = 'block';
      clearTimeout(el._timer);
      el._timer = setTimeout(() => { el.style.display = 'none'; }, ms);
    }

    async function api(path, opts = {}) {
      const res = await fetch(path, {
        headers: { 'Content-Type': 'application/json' },
        ...opts
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
      return data;
    }

    function esc(s) {
      return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }

    function switchTab(name, btn) {
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
      btn.classList.add('active');
      document.getElementById('panel-' + name).classList.add('active');
    }

    async function loadOverview() {
      const data = await api('/api/overview');
      const s = data.stats;
      const cfg = data.config;
      document.getElementById('config-status').textContent =
        `LLM: ${cfg.llm_provider}/${cfg.llm_model} | Serper: ${cfg.serper_ready ? '已配置' : '未配置'} | Gmail: ${cfg.gmail_ready ? cfg.gmail_address : '未配置'}`;

      const cards = [
        ['总潜在客户', s.total_leads],
        ['已获取邮箱', s.with_email],
        ['高匹配客户 (≥60)', s.qualified],
        ['待审核草稿', s.pending_drafts],
        ['跟进中客户', s.contacted],
        ['已收到回复', s.replied],
      ];
      document.getElementById('stats-grid').innerHTML = cards.map(([k, v]) =>
        `<div class="stat-card"><div class="stat-label">${esc(k)}</div><div class="stat-val">${esc(v)}</div></div>`
      ).join('');
    }

    async function loadDrafts() {
      const status = document.getElementById('draft-status-filter').value;
      const data = await api('/api/drafts?status=' + encodeURIComponent(status));
      const box = document.getElementById('drafts-list');
      if (!data.drafts.length) {
        box.innerHTML = '<div class="card muted">当前状态下暂无邮件草稿。</div>';
        return;
      }
      box.innerHTML = data.drafts.map(d => {
        const sc = d.lead_match_score ?? '-';
        const badgeCls = sc >= 75 ? 'badge-high' : (sc >= 55 ? 'badge-mid' : '');
        const readonly = d.status === 'sent' ? 'readonly' : '';
        return `
          <div class="card" id="draft-card-${d.id}">
            <div class="row" style="justify-content:space-between;">
              <div>
                <strong>#${d.id} · ${esc(d.lead_name)}</strong>
                <span class="badge ${badgeCls}">匹配分 ${esc(sc)}</span>
                <span class="badge">${esc(d.lead_business_type || '未分类')}</span>
                <span class="badge">第 ${d.step_number} 轮${d.step_number > 1 ? '跟进' : '开发信'}</span>
                ${d.gmail_synced_at ? '<span class="badge badge-replied">已同步 Gmail 草稿箱</span>' : ''}
              </div>
              <div class="muted">${d.lead_website ? `<a href="${esc(d.lead_website)}" target="_blank">${esc(d.lead_website)}</a>` : ''}</div>
            </div>
            <div class="muted" style="margin-top:6px;">AI 评估：${esc(d.lead_match_reason || '无')}</div>
            ${d.error_message ? `<div style="color:var(--danger);font-size:12px;margin-top:4px;">错误: ${esc(d.error_message)}</div>` : ''}
            <div class="col-2" style="margin-top:8px;">
              <div>
                <label>收件人邮箱</label>
                <input id="d-to-${d.id}" value="${esc(d.to_email)}" ${readonly} />
              </div>
              <div>
                <label>邮件主题</label>
                <input id="d-sub-${d.id}" value="${esc(d.subject)}" ${readonly} />
              </div>
            </div>
            <label>邮件正文（可修改后再确认发送）</label>
            <textarea id="d-body-${d.id}" ${readonly}>${esc(d.body)}</textarea>
            ${d.status === 'pending_review' ? `
              <div class="row" style="margin-top:10px; justify-content:space-between;">
                <div class="row">
                  <button class="btn" onclick="saveDraft(${d.id})">保存修改</button>
                  <button class="btn" onclick="syncGmailDraft(${d.id})">写入 Gmail 草稿箱</button>
                  <button class="btn btn-danger" onclick="discardDraft(${d.id})">丢弃草稿</button>
                </div>
                <button class="btn btn-success" onclick="confirmSend(${d.id})">人工确认并立即发送</button>
              </div>
            ` : `<div class="muted" style="margin-top:8px;">发送时间: ${esc(d.sent_at || '-')} | Message-ID: ${esc(d.message_id || '-')}</div>`}
          </div>
        `;
      }).join('');
    }

    async function saveDraft(id) {
      try {
        await api(`/api/drafts/${id}`, {
          method: 'PATCH',
          body: JSON.stringify({
            to_email: document.getElementById(`d-to-${id}`).value,
            subject: document.getElementById(`d-sub-${id}`).value,
            body: document.getElementById(`d-body-${id}`).value,
          })
        });
        showToast(`草稿 #${id} 已保存`);
      } catch (e) { showToast('保存失败: ' + e.message); }
    }

    async function syncGmailDraft(id) {
      try {
        await saveDraft(id);
        showToast(`正在同步草稿 #${id} 到 Gmail 草稿箱...`);
        await api(`/api/drafts/${id}/sync-gmail`, { method: 'POST', body: '{}' });
        showToast(`草稿 #${id} 已写入 Gmail 草稿箱`);
        loadDrafts();
      } catch (e) { showToast('同步失败: ' + e.message); }
    }

    async function confirmSend(id) {
      const to = document.getElementById(`d-to-${id}`).value.trim();
      if (!to) { showToast('请先填写收件人邮箱'); return; }
      if (!confirm(`确认立即通过 Gmail 发送草稿 #${id} 至 ${to} 吗？`)) return;
      try {
        await saveDraft(id);
        showToast(`正在发送至 ${to}...`);
        await api(`/api/drafts/${id}/send`, { method: 'POST', body: '{}' });
        showToast(`发送成功！已安排后续跟进计划。`);
        refreshAll();
      } catch (e) { showToast('发送失败: ' + e.message); }
    }

    async function discardDraft(id) {
      if (!confirm(`确定丢弃草稿 #${id} 吗？`)) return;
      try {
        await api(`/api/drafts/${id}/discard`, { method: 'POST', body: '{}' });
        showToast(`草稿 #${id} 已丢弃`);
        refreshAll();
      } catch (e) { showToast('操作失败: ' + e.message); }
    }

    async function loadLeads() {
      const q = document.getElementById('lead-search').value.trim();
      const stage = document.getElementById('lead-stage').value;
      const minScore = document.getElementById('lead-min-score').value.trim();
      const params = new URLSearchParams();
      if (q) params.set('q', q);
      if (stage) params.set('stage', stage);
      if (minScore) params.set('min_score', minScore);
      const data = await api('/api/leads?' + params.toString());
      const tbody = document.getElementById('leads-tbody');
      if (!data.leads.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="muted">暂无匹配的客户记录。</td></tr>';
        return;
      }
      tbody.innerHTML = data.leads.map(l => `
        <tr>
          <td>#${l.id}</td>
          <td>
            <strong>${esc(l.name)}</strong><br/>
            <span class="muted">${esc(l.category)} · ${esc(l.country || l.address)}</span><br/>
            ${l.website ? `<a href="${esc(l.website)}" target="_blank" class="muted">${esc(l.website)}</a>` : '<span class="muted">无官网</span>'}
          </td>
          <td>
            <span class="badge">${esc(l.business_type || '待识别')}</span>
            <span class="badge ${l.match_score >= 70 ? 'badge-high' : ''}">分: ${l.match_score ?? '-'}</span>
          </td>
          <td>${esc(l.selected_email || '-')}</td>
          <td><span class="badge ${l.stage === 'replied' ? 'badge-replied' : ''}">${esc(l.stage)}</span></td>
          <td><button class="btn" onclick="viewLead(${l.id})">详情</button></td>
        </tr>
      `).join('');
    }

    async function viewLead(id) {
      const data = await api(`/api/leads/${id}`);
      const l = data.lead;
      const msgs = data.messages || [];
      let emails = [];
      try { emails = JSON.parse(l.emails_json || '[]'); } catch {}
      const el = document.getElementById('lead-detail-card');
      el.style.display = 'block';
      el.innerHTML = `
        <div class="row" style="justify-content:space-between;">
          <h3 style="margin:0;">#${l.id} ${esc(l.name)}</h3>
          <button class="btn" onclick="document.getElementById('lead-detail-card').style.display='none'">关闭</button>
        </div>
        <p class="muted">地址: ${esc(l.address)} | 电话: ${esc(l.phone)} | 评分: ${esc(l.rating ?? '-')} (${esc(l.reviews_count ?? 0)} 评论)</p>
        <p><strong>AI 匹配理由：</strong>${esc(l.match_reason || '暂无')}</p>
        <p><strong>官网摘要：</strong><span class="muted">${esc((l.site_summary || '').slice(0, 600))}</span></p>
        <div class="col-2">
          <div>
            <label>修改选定联系邮箱（候选: ${emails.map(e => e.email).join(', ') || '无'}）</label>
            <input id="ld-email-${l.id}" value="${esc(l.selected_email)}" />
          </div>
          <div>
            <label>人工备注</label>
            <input id="ld-notes-${l.id}" value="${esc(l.notes)}" />
          </div>
        </div>
        <div style="margin-top:8px;">
          <button class="btn btn-primary" onclick="saveLead(${l.id})">更新客户信息</button>
        </div>
        <h4 style="margin-top:16px;">往来邮件追踪记录 (${msgs.length})</h4>
        ${msgs.length ? msgs.map(m => `
          <div class="msg-box ${esc(m.direction)}">
            <div><strong>${m.direction === 'inbound' ? '客户回复' : '我方发出'}</strong> · ${esc(m.received_or_sent_at)} · ${esc(m.subject)}</div>
            <div class="muted">${esc(m.from_email)} → ${esc(m.to_email)}</div>
            <div style="white-space:pre-wrap;margin-top:6px;">${esc((m.body_text || m.snippet || '').slice(0, 1000))}</div>
          </div>
        `).join('') : '<div class="muted">暂无发信或回复记录。</div>'}
      `;
      el.scrollIntoView({ behavior: 'smooth' });
    }

    async function saveLead(id) {
      try {
        await api(`/api/leads/${id}`, {
          method: 'PATCH',
          body: JSON.stringify({
            selected_email: document.getElementById(`ld-email-${id}`).value,
            notes: document.getElementById(`ld-notes-${id}`).value,
          })
        });
        showToast('客户信息已更新');
        loadLeads();
      } catch (e) { showToast('更新失败: ' + e.message); }
    }

    async function runDiscover() {
      const query = document.getElementById('disc-query').value.trim();
      const location = document.getElementById('disc-location').value.trim();
      const gl = document.getElementById('disc-gl').value.trim();
      const pages = parseInt(document.getElementById('disc-pages').value || '1', 10);
      if (!query) { showToast('请输入搜索关键词'); return; }
      try {
        showToast('正在调用 Serper Maps 搜索...', 10000);
        const res = await api('/api/actions/discover', {
          method: 'POST',
          body: JSON.stringify({ query, location, gl, pages })
        });
        showToast(`搜索完成：找到 ${res.total_found} 家，新增 ${res.new_leads} 家客户`);
        refreshAll();
      } catch (e) { showToast('搜索失败: ' + e.message); }
    }

    async function runEnrich() {
      try {
        showToast('正在抓取官网、提取邮箱并由 AI 评估打分（请稍候）...', 20000);
        const res = await api('/api/actions/enrich', { method: 'POST', body: JSON.stringify({ limit: 20 }) });
        showToast(`处理 ${res.processed} 家：抓站成功 ${res.crawled_ok}，发现邮箱 ${res.emails_found}，生成草稿 ${res.drafts_created}`);
        refreshAll();
      } catch (e) { showToast('处理失败: ' + e.message); }
    }

    async function runSyncReplies() {
      try {
        showToast('正在连接 Gmail IMAP 检查客户回复...', 10000);
        const res = await api('/api/actions/sync-replies', { method: 'POST', body: JSON.stringify({ days: 14 }) });
        showToast(`回复同步完成：新增 ${res.new_replies_logged} 条客户回复`);
        refreshAll();
      } catch (e) { showToast('同步失败: ' + e.message); }
    }

    async function runFollowups() {
      try {
        showToast('正在为到期未回复客户生成跟进草稿...', 10000);
        const res = await api('/api/actions/prepare-followups', { method: 'POST', body: JSON.stringify({ limit: 20 }) });
        showToast(`到期客户 ${res.due_leads} 家，已生成 ${res.drafts_created} 封跟进草稿`);
        refreshAll();
      } catch (e) { showToast('生成失败: ' + e.message); }
    }

    function refreshAll() {
      loadOverview().catch(e => showToast(e.message));
      loadDrafts().catch(e => showToast(e.message));
      loadLeads().catch(e => showToast(e.message));
    }

    refreshAll();
  </script>
</body>
</html>
"""


def make_handler(pipeline: TradePipeline) -> type[BaseHTTPRequestHandler]:
    """Build a request handler class bound to a TradePipeline instance."""

    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html_text: str) -> None:
            raw = html_text.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if path == "/":
                    self._send_html(HTML_PAGE)
                    return

                if path == "/api/overview":
                    cfg = pipeline.config
                    self._send_json(
                        {
                            "stats": pipeline.db.get_dashboard_stats(),
                            "config": {
                                "llm_provider": cfg.llm_provider,
                                "llm_model": cfg.llm_model,
                                "serper_ready": bool(cfg.serper_api_key and "your_" not in cfg.serper_api_key),
                                "gmail_ready": bool(cfg.gmail_address and cfg.gmail_app_password),
                                "gmail_address": cfg.gmail_address,
                            },
                        }
                    )
                    return

                if path == "/api/drafts":
                    status = (qs.get("status") or ["pending_review"])[0]
                    drafts = pipeline.db.list_drafts(status=status or None, limit=150)
                    self._send_json({"drafts": drafts})
                    return

                if path == "/api/leads":
                    stage = (qs.get("stage") or [""])[0] or None
                    q = (qs.get("q") or [""])[0] or None
                    min_score_raw = (qs.get("min_score") or [""])[0]
                    min_score = int(min_score_raw) if min_score_raw.isdigit() else None
                    leads = pipeline.db.list_leads(
                        stage=stage, min_score=min_score, search=q, limit=200
                    )
                    self._send_json({"leads": leads})
                    return

                m = re.fullmatch(r"/api/leads/(\d+)", path)
                if m:
                    lead_id = int(m.group(1))
                    lead = pipeline.db.get_lead(lead_id)
                    if not lead:
                        self._send_json({"error": "Lead not found"}, 404)
                        return
                    messages = pipeline.db.list_messages_for_lead(lead_id)
                    self._send_json({"lead": lead, "messages": messages})
                    return

                self._send_json({"error": "Not found"}, 404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)

        def do_PATCH(self) -> None:  # noqa: N802
            path = urllib.parse.urlparse(self.path).path
            try:
                body = self._read_json_body()
                m_draft = re.fullmatch(r"/api/drafts/(\d+)", path)
                if m_draft:
                    draft_id = int(m_draft.group(1))
                    pipeline.db.update_draft(
                        draft_id,
                        to_email=body.get("to_email"),
                        subject=body.get("subject"),
                        body=body.get("body"),
                    )
                    self._send_json({"ok": True, "draft": pipeline.db.get_draft(draft_id)})
                    return

                m_lead = re.fullmatch(r"/api/leads/(\d+)", path)
                if m_lead:
                    lead_id = int(m_lead.group(1))
                    pipeline.db.update_lead_fields(lead_id, **body)
                    self._send_json({"ok": True, "lead": pipeline.db.get_lead(lead_id)})
                    return

                self._send_json({"error": "Not found"}, 404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 400)

        def do_POST(self) -> None:  # noqa: N802
            path = urllib.parse.urlparse(self.path).path
            try:
                body = self._read_json_body()

                m_sync = re.fullmatch(r"/api/drafts/(\d+)/sync-gmail", path)
                if m_sync:
                    res = pipeline.sync_draft_to_gmail(int(m_sync.group(1)))
                    self._send_json(res)
                    return

                m_send = re.fullmatch(r"/api/drafts/(\d+)/send", path)
                if m_send:
                    res = pipeline.send_confirmed_draft(int(m_send.group(1)))
                    self._send_json(res)
                    return

                m_disc = re.fullmatch(r"/api/drafts/(\d+)/discard", path)
                if m_disc:
                    pipeline.db.update_draft(int(m_disc.group(1)), status="discarded")
                    self._send_json({"ok": True})
                    return

                if path == "/api/actions/discover":
                    res = pipeline.discover(
                        query=str(body.get("query") or "").strip(),
                        location=str(body.get("location") or "").strip(),
                        gl=str(body.get("gl") or "").strip(),
                        pages=int(body.get("pages") or 1),
                    )
                    self._send_json(res)
                    return

                if path == "/api/actions/enrich":
                    res = pipeline.enrich(
                        limit=int(body.get("limit") or 20),
                        sync_gmail_drafts=bool(body.get("sync_gmail_drafts", False)),
                    )
                    self._send_json(res)
                    return

                if path == "/api/actions/sync-replies":
                    res = pipeline.sync_replies(days=int(body.get("days") or 14))
                    self._send_json(res)
                    return

                if path == "/api/actions/prepare-followups":
                    res = pipeline.prepare_followups(limit=int(body.get("limit") or 20))
                    self._send_json(res)
                    return

                self._send_json({"error": "Not found"}, 404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 400)

    return DashboardHandler


def create_server(
    pipeline: TradePipeline,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer for the review UI."""
    handler_cls = make_handler(pipeline)
    return ThreadingHTTPServer((host, port), handler_cls)
