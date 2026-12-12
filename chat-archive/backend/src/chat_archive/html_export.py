"""Bounded, unified offline HTML reader and versioned ChatLab sidecars for exports."""

from __future__ import annotations

import hashlib
import html
import io
import json
import re
import shutil
import sqlite3
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta, timezone
from functools import cache
from pathlib import Path
from typing import Protocol, TextIO, cast
from urllib.parse import quote, urlsplit

from chat_archive.domain.errors import ArchiveError
from chat_archive.image_format import plain_image_format
from chat_archive.query import MESSAGE_ORDER_COLUMNS


class HtmlScope(Protocol):
    @property
    def title(self) -> str: ...

    @property
    def account_id(self) -> str: ...

    @property
    def attachment_kinds(self) -> tuple[str, ...]: ...


_READER_STYLE = """
:root{color-scheme:light;--paper:#f1f0eb;--surface:#ffffff;--surface-soft:#faf9f5;--surface-sunken:#e9e7df;
--ink:#18181b;--ink-strong:#111113;--ink-soft:#52504a;--ink-faint:#68645c;--rule:#dfdcd3;--rule-soft:#eceae2;
--accent-solid:#147a3d;--accent-ink:#0f6d34;--safe-bg:#e3f1e8;--safe-border:#c2dfc9;
--amber-bg:#fef4e6;--amber-ink:#8a5610;--amber-border:#ecd1a8}
*{box-sizing:border-box}
html,body{height:100%;margin:0;background:var(--paper);color:var(--ink);
font:14px/1.55 "Noto Sans SC","Source Han Sans SC","PingFang SC","Microsoft YaHei",sans-serif}
a{color:var(--accent-ink);text-decoration:none}a:hover{text-decoration:underline}
button,input,select{font:inherit;color:inherit}
button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible,a:focus-visible{
outline:2px solid var(--accent-solid);outline-offset:2px}
[hidden]{display:none!important}
.unzip-banner{position:sticky;top:0;z-index:40;padding:10px 16px;background:var(--amber-bg);color:var(--amber-ink);
border-bottom:1px solid var(--amber-border);font-size:13px;text-align:center}
.reader-app{display:flex;height:100dvh;min-height:0;overflow:hidden;background:var(--paper)}
.reader-app.is-single{justify-content:center}
.reader-sidebar{width:288px;flex:none;display:flex;flex-direction:column;min-height:0;background:var(--surface-soft);
border-right:1px solid var(--rule)}
.sidebar-head{padding:14px 16px 10px;border-bottom:1px solid var(--rule-soft)}
.sidebar-head h1{margin:0;font-size:17px;line-height:1.35;color:var(--ink-strong);overflow-wrap:anywhere}
.sidebar-head p{margin:4px 0 0;color:var(--ink-soft);font-size:12px}
.sidebar-filter-wrap{padding:10px 12px 8px;border-bottom:1px solid var(--rule-soft)}
.sidebar-filter{width:100%;min-height:36px;padding:6px 10px;border:1px solid var(--rule);border-radius:8px;
background:var(--surface);font-size:13px}
.conv-list{flex:1;min-height:0;overflow:auto;padding:8px}
.conv-item{width:100%;display:flex;align-items:center;gap:10px;padding:10px 10px;margin-bottom:4px;border:1px solid transparent;
border-radius:10px;background:transparent;text-align:left;cursor:pointer;min-height:48px}
.conv-item:hover{background:var(--surface-sunken)}
.conv-item.is-active{background:var(--safe-bg);border-color:var(--safe-border)}
.conv-item-meta{min-width:0;flex:1}
.conv-item-name{display:block;font-weight:600;color:var(--ink-strong);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.conv-item.is-active .conv-item-name{color:var(--accent-ink)}
.conv-item-sub{display:block;font-size:12px;color:var(--ink-soft);margin-top:2px}
.sidebar-backdrop{position:fixed;inset:0;z-index:25;background:rgb(18 18 20 / 0.38)}
.reader-main{flex:1;min-width:0;min-height:0;display:flex;flex-direction:column;position:relative;background:var(--paper)}
.reader-app.is-single .reader-main{max-width:920px;width:100%;border-inline:1px solid var(--rule-soft);background:var(--paper)}
.reader-topbar{flex:none;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
padding:10px 18px;background:var(--surface-soft);border-bottom:1px solid var(--rule);z-index:10}
.topbar-title-group{display:flex;align-items:center;gap:10px;min-width:0;flex:1 1 200px}
.drawer-toggle{display:none;align-items:center;gap:6px;min-height:36px;padding:6px 10px;border:1px solid var(--rule);
border-radius:8px;background:var(--surface);font-size:13px;font-weight:600;cursor:pointer;flex:none}
.topbar-titles{min-width:0}
.topbar-titles h2{margin:0;font-size:17px;line-height:1.3;color:var(--ink-strong);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.topbar-titles small{display:block;color:var(--ink-soft);font-size:12px;margin-top:1px}
.search-box{display:flex;align-items:center;gap:6px;flex:0 1 320px;min-width:180px;max-width:100%;
padding:0 10px;min-height:38px;border:1px solid var(--rule);border-radius:10px;background:var(--surface)}
.search-box:focus-within{border-color:var(--accent-solid);box-shadow:0 0 0 2px rgb(20 122 61 / 0.14)}
.search-box input{flex:1;min-width:0;border:0;background:transparent;outline:none;padding:6px 0;font-size:13px}
.search-clear{border:0;background:transparent;color:var(--ink-soft);cursor:pointer;padding:2px 6px;border-radius:6px;
font-size:16px;line-height:1;min-width:28px;min-height:28px}
.search-clear:hover{background:var(--surface-sunken);color:var(--ink-strong)}
.search-nav-bar{flex:none;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;
padding:7px 18px;background:var(--safe-bg);border-bottom:1px solid var(--safe-border);font-size:13px;color:var(--accent-ink)}
.search-nav-actions{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.pill-btn{min-height:32px;padding:4px 10px;border:1px solid var(--rule);border-radius:8px;background:var(--surface);
color:var(--ink);font-size:12px;cursor:pointer}
.pill-btn:hover:not(:disabled){background:var(--surface-sunken)}
.pill-btn:disabled{opacity:.48;cursor:default}
.pill-btn.is-active,.pill-btn.is-active:hover:not(:disabled){background:var(--accent-solid);border-color:var(--accent-solid);color:#fff;font-weight:600}
.search-panel{position:absolute;top:60px;right:18px;left:18px;z-index:20;max-height:min(68dvh,520px);
display:flex;flex-direction:column;background:var(--surface);border:1px solid var(--rule);border-radius:12px;
box-shadow:0 12px 32px rgb(18 18 20 / 0.14);overflow:hidden}
.search-panel-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;
padding:10px 14px;border-bottom:1px solid var(--rule-soft);background:var(--surface-soft)}
.search-scopes{display:flex;align-items:center;gap:6px}
.search-status{font-size:12px;color:var(--ink-soft)}
.search-results{flex:1;min-height:0;overflow:auto}
.search-hit{width:100%;display:block;text-align:left;padding:10px 14px;border:0;border-bottom:1px solid var(--rule-soft);
background:transparent;cursor:pointer}
.search-hit:hover{background:var(--surface-soft)}
.search-hit-meta{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;color:var(--ink-soft);margin-bottom:3px}
.search-hit-conv{padding:1px 6px;border-radius:4px;background:var(--safe-bg);color:var(--accent-ink);font-weight:600}
.search-hit-snippet{margin:0;font-size:13px;color:var(--ink);overflow-wrap:anywhere;line-height:1.45}
.search-hit-snippet mark{background:#d7eedf;color:var(--ink-strong);padding:0 2px;border-radius:3px}
.search-empty{padding:24px 16px;text-align:center;color:var(--ink-soft);font-size:13px}
.reader-scroll{flex:1;min-height:0;overflow:auto;padding:18px 20px 28px;overscroll-behavior:contain}
.reader-scroll .export-doc-body{max-width:840px;margin:0 auto}
.reader-empty{max-width:480px;margin:48px auto;padding:24px;text-align:center;color:var(--ink-soft);
background:var(--surface);border:1px solid var(--rule);border-radius:12px}
.reader-pager{flex:none;display:flex;align-items:center;justify-content:center;gap:10px;padding:10px 16px;
background:var(--surface-soft);border-top:1px solid var(--rule);font-size:13px}
.reader-pager select{min-height:32px;padding:4px 8px;border:1px solid var(--rule);border-radius:8px;background:var(--surface)}
.export-doc-row{scroll-margin-top:24px;border-radius:10px;transition:background-color .25s ease}
.export-doc-row:target,.export-doc-row.is-jump-flash{background:rgb(20 122 61 / 0.12);padding:4px 6px;margin-inline:-6px}
.offline-img-link{display:inline-block;max-width:100%}
.offline-img-link img{display:block;max-width:min(100%,260px);max-height:300px;border-radius:8px;cursor:zoom-in}
.msg-bubble>small,.offline-media-note{display:block;margin-top:4px;color:var(--ink-soft);font-size:12px}
audio,video{display:block;max-width:100%;border-radius:8px;margin-top:4px}
.missing{color:var(--amber-ink);background:var(--amber-bg);border:1px solid var(--amber-border);
border-radius:8px;padding:8px 10px;font-size:13px}
.msg-bubble.has-file-card{padding:0;background:transparent;border:0;box-shadow:none}
.msg-bubble.has-file-card.has-tail::before{display:none}
.offline-file{display:grid;gap:4px;min-width:min(220px,100%);max-width:100%;padding:10px 12px;border:1px solid var(--rule);
border-radius:10px;background:var(--surface);box-shadow:0 1px 2px rgb(24 24 27 / 0.06);color:var(--ink);overflow-wrap:anywhere}
.offline-file strong{font-size:14px;color:var(--ink-strong)}
.offline-file-save{display:inline-flex;align-items:center;min-height:36px;justify-self:start;font-weight:600;color:var(--accent-ink)}
.offline-file details{margin:0;font-size:12px}
.offline-file summary{cursor:pointer;color:var(--ink-soft)}
.offline-file code{display:block;margin-top:4px;overflow-wrap:anywhere;color:var(--ink-soft)}
.offline-reply{display:inline-flex;flex-direction:column;gap:2px;max-width:100%;margin-top:2px;padding:5px 10px;
border-radius:8px;border-inline-start:2px solid var(--safe-border);background:rgb(255 255 255 / 0.72);
color:var(--ink-soft);font-size:12px;line-height:1.45;overflow-wrap:anywhere}
a.offline-reply:hover{background:var(--surface);color:var(--accent-ink);text-decoration:none}
.offline-reply.is-static{background:rgb(255 255 255 / 0.52)}
.offline-reply small{color:var(--ink-faint);font-size:11px}
.offline-card{display:grid;gap:4px;min-width:min(180px,100%);max-width:100%}
.offline-card-badge{display:inline-block;width:fit-content;padding:1px 7px;border-radius:999px;
background:var(--surface-sunken);color:var(--ink-soft);font-size:11px;font-weight:600}
.offline-card-title{font-weight:600;color:var(--ink-strong);overflow-wrap:anywhere}
.offline-card-sub{margin:0;font-size:12px;color:var(--ink-soft);overflow-wrap:anywhere}
.msg-bubble.has-merged-forward{padding:10px 12px;min-width:min(260px,72vw)}
.offline-mf{display:grid;gap:6px;min-width:0}
.offline-mf-head{display:flex;align-items:baseline;justify-content:space-between;gap:10px;flex-wrap:wrap}
.offline-mf-title{font-size:14px;font-weight:700;color:var(--ink-strong);overflow-wrap:anywhere}
.offline-mf-badge{font-size:11px;color:var(--ink-soft);white-space:nowrap}
.offline-mf-preview{display:grid;gap:2px;padding-left:8px;border-left:2px solid var(--safe-border)}
.offline-mf-preview p{margin:0;font-size:12px;color:var(--ink-soft);overflow-wrap:anywhere;
display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.offline-mf:has(> .offline-mf-details[open]) > .offline-mf-preview{display:none}
.offline-mf-details{margin:2px 0 0;border-top:1px solid var(--rule-soft);padding-top:6px}
.offline-mf-details > summary{cursor:pointer;list-style:none;display:flex;align-items:center;justify-content:space-between;
gap:8px;font-size:12px;font-weight:600;color:#0f6d34;user-select:none;padding:2px 0}
.offline-mf-details > summary::-webkit-details-marker{display:none}
.offline-mf-details > summary::after{content:"›";display:inline-block;width:14px;text-align:center;font-size:15px;line-height:1;transition:transform .16s ease}
.offline-mf-details[open] > summary::after{transform:rotate(90deg)}
.offline-mf-items{display:grid;gap:8px;margin-top:8px;padding:8px 10px;border-radius:8px;
background:var(--surface);border:1px solid var(--rule-soft);color:var(--ink)}
.offline-mf-item{display:grid;gap:4px;padding-bottom:8px;border-bottom:1px solid var(--rule-soft)}
.offline-mf-item:last-child{padding-bottom:0;border-bottom:0}
.offline-mf-item-meta{display:flex;align-items:baseline;justify-content:space-between;gap:8px;font-size:12px;color:var(--ink-soft)}
.offline-mf-item-meta strong{color:var(--ink-strong);font-weight:600}
.offline-mf-item-text{margin:0;font-size:13px;white-space:pre-wrap;overflow-wrap:anywhere}
.offline-mf-more{margin:0;font-size:12px;color:var(--ink-soft)}
.offline-mf-nested{margin-top:4px;padding:6px 8px;border:1px solid var(--rule);border-radius:8px;background:var(--surface-soft)}
.offline-mf-nested > summary{cursor:pointer;font-size:12px;font-weight:600;color:var(--accent-ink)}
.lightbox{position:fixed;inset:0;z-index:50;display:flex;flex-direction:column;align-items:center;justify-content:center;
gap:12px;padding:20px;background:rgb(15 16 18 / 0.88)}
.lightbox img{max-width:min(94vw,1200px);max-height:82dvh;object-fit:contain;border-radius:8px;background:#111}
.lightbox-bar{display:flex;align-items:center;gap:12px}
.lightbox-bar a,.lightbox-bar button{padding:7px 14px;border-radius:8px;border:1px solid rgb(255 255 255 / 0.25);
background:rgb(255 255 255 / 0.12);color:#fff;font-size:13px;cursor:pointer;text-decoration:none}
.lightbox-bar a:hover,.lightbox-bar button:hover{background:rgb(255 255 255 / 0.22)}
@media(max-width:768px){
  .reader-sidebar{position:fixed;top:0;bottom:0;left:0;z-index:30;width:min(84vw,300px);
  transform:translateX(-100%);transition:transform .2s ease;box-shadow:0 8px 32px rgb(0 0 0 / 0.2)}
  .reader-app.is-drawer-open .reader-sidebar{transform:translateX(0)}
  .drawer-toggle{display:inline-flex}
  .reader-topbar{padding:10px 12px}
  .search-box{flex:1 1 100%;order:3}
  .search-panel{top:106px;left:10px;right:10px}
  .reader-scroll{padding:14px 12px 24px}
  .msg-content{max-width:86%}
  .reader-app.is-single .reader-main{border-inline:0}
}
@media(prefers-reduced-motion:reduce){.reader-sidebar,.offline-mf-details > summary::after,.export-doc-row{transition:none}}
.print-btn{white-space:nowrap;flex:none}
.lj-print-root{display:none}
.lj-print-header{padding:0 0 12px;margin:0 0 14px;border-bottom:1px solid #d4cbb8}
.lj-print-header h1{margin:0 0 4px;font-size:18px;color:#18181b}
.lj-print-header p{margin:0;font-size:12px;color:#52525b}
@media print{
  @page{margin:14mm}
  .reader-app{height:auto;overflow:visible}
  .reader-sidebar,.reader-topbar,.reader-pager,.search-panel,.search-nav-bar,.lightbox,.print-btn{display:none!important}
  .reader-scroll{overflow:visible;padding:0}
  body.is-printing .reader-app,body.is-printing .lightbox,body.is-printing .unzip-banner{display:none!important}
  body.is-printing .lj-print-root{display:block!important}
  .export-doc-row,.offline-mf,.export-doc-file,.export-doc-card,.offline-mf-details{break-inside:avoid;page-break-inside:avoid}
}
"""

_READER_SCRIPT = r"""
(() => {
  const META = window.__LJ_EXPORT__;
  if (!META) return;
  const app = document.getElementById('reader-app');
  const stream = document.getElementById('chat-stream');
  const scrollArea = document.getElementById('reader-scroll');
  const titleEl = document.getElementById('chat-title');
  const subEl = document.getElementById('chat-subtitle');
  const pagerEl = document.getElementById('reader-pager');
  const prevBtn = document.getElementById('page-prev');
  const nextBtn = document.getElementById('page-next');
  const pageSelect = document.getElementById('page-select');
  const pageTotalEl = document.getElementById('page-total');
  const searchInput = document.getElementById('chat-search');
  const searchClear = document.getElementById('search-clear');
  const searchPanel = document.getElementById('search-panel');
  const searchResultsEl = document.getElementById('search-results');
  const searchStatusEl = document.getElementById('search-status');
  const searchNavBar = document.getElementById('search-nav-bar');
  const searchNavText = document.getElementById('search-nav-text');
  const unzipBanner = document.getElementById('unzip-banner');
  const drawerBtn = document.getElementById('drawer-toggle');
  const backdrop = document.getElementById('sidebar-backdrop');
  const convFilter = document.getElementById('conv-filter');
  const lightbox = document.getElementById('lj-lightbox');
  const lightboxImg = document.getElementById('lj-lightbox-img');
  const lightboxOpen = document.getElementById('lj-lightbox-open');
  const lightboxClose = document.getElementById('lj-lightbox-close');
  const printBtn = document.getElementById('print-btn');
  const printRoot = document.getElementById('lj-print-root');

  const convs = META.conversations || [];
  const pageCache = new Map();
  if (convs.length > 0 && stream) {
    pageCache.set('0:1', stream.innerHTML);
  }
  const searchChunkCache = new Map();
  let currentConv = 0;
  let currentPage = 1;
  let searchScope = 'current';
  let searchRun = 0;
  let activeHits = [];
  let activeHitIdx = -1;
  let flashTimer = null;
  let navVersion = 0;
  let scriptQueue = Promise.resolve();

  const showUnzipHint = () => { if (unzipBanner) unzipBanner.hidden = false; };
  const pad2 = n => String(n).padStart(2, '0');
  const formatTime = ts => {
    if (!ts) return '';
    const d = new Date((Number(ts) + 8 * 3600) * 1000);
    return d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate())
      + ' ' + pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes());
  };
  const formatDate = ts => {
    if (!ts) return '';
    const d = new Date((Number(ts) + 8 * 3600) * 1000);
    return d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate());
  };
  const loadScript = (src, globalKey) => {
    const job = () => new Promise((resolve, reject) => {
      delete window[globalKey];
      const s = document.createElement('script');
      s.src = src;
      s.onload = () => {
        const val = window[globalKey];
        delete window[globalKey];
        s.remove();
        resolve(val);
      };
      s.onerror = () => {
        s.remove();
        showUnzipHint();
        reject(new Error('load failed'));
      };
      document.head.appendChild(s);
    });
    const next = scriptQueue.then(job, job);
    scriptQueue = next.catch(() => {});
    return next;
  };

  const loadPageHtml = async (convIdx, pageNum) => {
    const key = convIdx + ':' + pageNum;
    if (pageCache.has(key)) return pageCache.get(key);
    const conv = convs[convIdx];
    if (!conv) return '';
    const htmlStr = await loadScript('data/pages/' + conv.stem + '-' + pageNum + '.js', '__LJ_PAGE__');
    const safe = typeof htmlStr === 'string' ? htmlStr : '';
    pageCache.set(key, safe);
    return safe;
  };

  const closeDrawer = () => {
    if (!app) return;
    app.classList.remove('is-drawer-open');
    if (backdrop) backdrop.hidden = true;
    if (drawerBtn) drawerBtn.setAttribute('aria-expanded', 'false');
  };
  const openDrawer = () => {
    if (!app) return;
    app.classList.add('is-drawer-open');
    if (backdrop) backdrop.hidden = false;
    if (drawerBtn) drawerBtn.setAttribute('aria-expanded', 'true');
  };

  const updateHeaderAndPager = () => {
    const conv = convs[currentConv];
    if (!conv) return;
    if (titleEl) titleEl.textContent = conv.name;
    if (subEl) {
      const range = conv.first_at && conv.last_at
        ? (formatDate(conv.first_at) === formatDate(conv.last_at)
            ? formatDate(conv.first_at)
            : formatDate(conv.first_at) + ' 至 ' + formatDate(conv.last_at))
        : '';
      subEl.textContent = conv.count.toLocaleString('zh-CN') + ' 条消息' + (range ? ' · ' + range : '') + ' · UTC+8';
    }
    document.querySelectorAll('.conv-item').forEach(btn => {
      const active = Number(btn.dataset.conv) === currentConv;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-current', active ? 'true' : 'false');
    });
    if (pagerEl) {
      pagerEl.hidden = conv.pages <= 1;
      if (conv.pages > 1) {
        if (prevBtn) prevBtn.disabled = currentPage <= 1;
        if (nextBtn) nextBtn.disabled = currentPage >= conv.pages;
        if (pageTotalEl) pageTotalEl.textContent = String(conv.pages);
        if (pageSelect) {
          if (pageSelect.options.length !== conv.pages) {
            pageSelect.replaceChildren();
            for (let p = 1; p <= conv.pages; p++) {
              const opt = document.createElement('option');
              opt.value = String(p);
              opt.textContent = '第 ' + p + ' 页';
              pageSelect.appendChild(opt);
            }
          }
          pageSelect.value = String(currentPage);
        }
      }
    }
  };

  const flashTarget = (domId, openDetails) => {
    const target = document.getElementById(domId);
    if (!target) return;
    if (openDetails) {
      target.querySelectorAll('details.offline-mf-details').forEach(d => { d.open = true; });
    }
    const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    target.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'center' });
    document.querySelectorAll('.export-doc-row.is-jump-flash').forEach(n => n.classList.remove('is-jump-flash'));
    target.classList.add('is-jump-flash');
    clearTimeout(flashTimer);
    flashTimer = setTimeout(() => target.classList.remove('is-jump-flash'), 2000);
  };

  const navigate = async (convIdx, pageNum, targetDomId, openDetails) => {
    if (!convs[convIdx]) return;
    const bounded = Math.max(1, Math.min(convs[convIdx].pages, pageNum));
    const needSwap = convIdx !== currentConv || bounded !== currentPage;
    const run = ++navVersion;
    closeDrawer();
    if (needSwap && stream) {
      let htmlStr;
      try {
        htmlStr = await loadPageHtml(convIdx, bounded);
      } catch {
        if (run !== navVersion) return;
        currentConv = convIdx;
        currentPage = bounded;
        updateHeaderAndPager();
        stream.innerHTML = '<p class="reader-empty">页面数据未能加载，请先将导出压缩包完整解压后再打开此网页。</p>';
        return;
      }
      if (run !== navVersion) return;
      currentConv = convIdx;
      currentPage = bounded;
      updateHeaderAndPager();
      stream.innerHTML = htmlStr;
      bindMediaGuards(stream);
      if (!targetDomId && scrollArea) scrollArea.scrollTop = 0;
    } else {
      currentConv = convIdx;
      currentPage = bounded;
      updateHeaderAndPager();
    }
    if (targetDomId) {
      requestAnimationFrame(() => {
        if (run === navVersion) flashTarget(targetDomId, Boolean(openDetails));
      });
    }
  };

  const bindMediaGuards = root => {
    root.querySelectorAll('img').forEach(img => {
      img.addEventListener('error', showUnzipHint, { once: true });
    });
  };
  if (stream) bindMediaGuards(stream);

  const buildHighlightedSnippet = (text, query) => {
    const clean = (text || '非文本消息').replace(/\s+/g, ' ').trim();
    const lower = clean.toLowerCase();
    const idx = lower.indexOf(query);
    let start = 0;
    let end = clean.length;
    if (clean.length > 140) {
      start = idx >= 0 ? Math.max(0, idx - 32) : 0;
      end = Math.min(clean.length, start + 140);
    }
    const slice = (start > 0 ? '…' : '') + clean.slice(start, end) + (end < clean.length ? '…' : '');
    const frag = document.createDocumentFragment();
    const sLower = slice.toLowerCase();
    let pos = 0;
    let found = sLower.indexOf(query, pos);
    while (found >= 0) {
      if (found > pos) frag.appendChild(document.createTextNode(slice.slice(pos, found)));
      const mark = document.createElement('mark');
      mark.textContent = slice.slice(found, found + query.length);
      frag.appendChild(mark);
      pos = found + query.length;
      found = sLower.indexOf(query, pos);
    }
    if (pos < slice.length) frag.appendChild(document.createTextNode(slice.slice(pos)));
    return frag;
  };

  const updateSearchNav = () => {
    if (!searchNavBar || !searchNavText) return;
    if (!activeHits.length || activeHitIdx < 0) {
      searchNavBar.hidden = true;
      return;
    }
    const q = searchInput ? searchInput.value.trim() : '';
    searchNavText.textContent = '「' + q + '」· 第 ' + (activeHitIdx + 1) + ' / ' + activeHits.length + ' 条';
    searchNavBar.hidden = false;
  };

  const jumpToHit = idx => {
    if (!activeHits.length) return;
    activeHitIdx = (idx + activeHits.length) % activeHits.length;
    const hit = activeHits[activeHitIdx];
    if (searchPanel) searchPanel.hidden = true;
    updateSearchNav();
    void navigate(hit[0], hit[1], hit[2], true);
  };

  const loadSearchChunk = async part => {
    if (searchChunkCache.has(part)) return searchChunkCache.get(part);
    const rows = await loadScript('data/search/' + part + '.js', '__LJ_SEARCH_CHUNK__');
    const safe = Array.isArray(rows) ? rows : [];
    searchChunkCache.set(part, safe);
    return safe;
  };

  const runSearch = async () => {
    if (!searchInput || !searchPanel || !searchResultsEl || !searchStatusEl) return;
    const raw = searchInput.value.trim();
    if (searchClear) searchClear.hidden = !raw;
    const run = ++searchRun;
    activeHits = [];
    activeHitIdx = -1;
    updateSearchNav();
    if (!raw) {
      searchPanel.hidden = true;
      searchResultsEl.replaceChildren();
      return;
    }
    const q = raw.toLowerCase();
    searchPanel.hidden = false;
    searchResultsEl.replaceChildren();
    searchStatusEl.textContent = '正在搜索…';
    const limit = 200;
    let truncated = false;
    const pushRows = rows => {
      for (const r of rows) {
        if (searchScope === 'current' && r[0] !== currentConv) continue;
        if (!(String(r[3]) + ' ' + String(r[4])).toLowerCase().includes(q)) continue;
        activeHits.push(r);
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'search-hit';
        const hitIndex = activeHits.length - 1;
        btn.addEventListener('click', () => jumpToHit(hitIndex));
        const meta = document.createElement('div');
        meta.className = 'search-hit-meta';
        if (convs.length > 1 && searchScope === 'all' && convs[r[0]]) {
          const badge = document.createElement('span');
          badge.className = 'search-hit-conv';
          badge.textContent = convs[r[0]].name;
          meta.appendChild(badge);
        }
        const sender = document.createElement('strong');
        sender.textContent = r[3] || '未知发送人';
        meta.appendChild(sender);
        const timeSpan = document.createElement('span');
        timeSpan.textContent = formatTime(r[5]);
        meta.appendChild(timeSpan);
        btn.appendChild(meta);
        const p = document.createElement('p');
        p.className = 'search-hit-snippet';
        p.appendChild(buildHighlightedSnippet(String(r[4] || ''), q));
        btn.appendChild(p);
        searchResultsEl.appendChild(btn);
        if (activeHits.length >= limit) {
          truncated = true;
          return true;
        }
      }
      return false;
    };

    if (Array.isArray(META.inlineSearch)) {
      pushRows(META.inlineSearch);
    } else {
      for (let part = 0; part < (META.searchParts || 0); part++) {
        if (run !== searchRun) return;
        try {
          const rows = await loadSearchChunk(part);
          if (run !== searchRun) return;
          if (pushRows(rows)) break;
        } catch {
          if (run !== searchRun) return;
          searchStatusEl.textContent = '搜索索引未能完整加载，请先解压整个导出包。';
          return;
        }
      }
    }
    if (run !== searchRun) return;
    if (activeHits.length === 0) {
      searchStatusEl.textContent = '0 条匹配';
      const empty = document.createElement('p');
      empty.className = 'search-empty';
      empty.textContent = searchScope === 'current' && convs.length > 1
        ? '当前会话未找到匹配记录，可切换到「全部会话」试试。'
        : '未找到匹配的聊天记录。';
      searchResultsEl.appendChild(empty);
    } else {
      searchStatusEl.textContent = truncated
        ? '先显示前 200 条，请输入更精确的关键词'
        : '找到 ' + activeHits.length + ' 条结果';
    }
  };

  let searchDebounce = null;
  if (searchInput) {
    searchInput.addEventListener('input', () => {
      clearTimeout(searchDebounce);
      searchDebounce = setTimeout(() => { void runSearch(); }, 120);
    });
    searchInput.addEventListener('keydown', e => {
      if (e.key === 'Enter' && activeHits.length > 0) {
        e.preventDefault();
        jumpToHit(activeHitIdx < 0 ? 0 : activeHitIdx + 1);
      } else if (e.key === 'Escape') {
        if (searchPanel && !searchPanel.hidden) {
          searchPanel.hidden = true;
        } else if (searchInput.value) {
          searchInput.value = '';
          void runSearch();
        }
      }
    });
    searchInput.addEventListener('focus', () => {
      if (searchInput.value.trim() && searchPanel && searchResultsEl && searchResultsEl.childElementCount > 0) {
        searchPanel.hidden = false;
      }
    });
  }
  if (searchClear) {
    searchClear.addEventListener('click', () => {
      if (searchInput) { searchInput.value = ''; searchInput.focus(); }
      void runSearch();
    });
  }
  document.querySelectorAll('[data-search-scope]').forEach(btn => {
    btn.addEventListener('click', () => {
      searchScope = btn.dataset.searchScope || 'current';
      document.querySelectorAll('[data-search-scope]').forEach(b => {
        b.classList.toggle('is-active', b === btn);
        b.setAttribute('aria-pressed', String(b === btn));
      });
      void runSearch();
    });
  });
  document.getElementById('search-panel-close')?.addEventListener('click', () => {
    if (searchPanel) searchPanel.hidden = true;
  });
  document.getElementById('search-nav-prev')?.addEventListener('click', () => jumpToHit(activeHitIdx - 1));
  document.getElementById('search-nav-next')?.addEventListener('click', () => jumpToHit(activeHitIdx + 1));
  document.getElementById('search-nav-list')?.addEventListener('click', () => {
    if (searchPanel) searchPanel.hidden = false;
  });
  document.getElementById('search-nav-clear')?.addEventListener('click', () => {
    if (searchInput) searchInput.value = '';
    void runSearch();
  });

  document.querySelectorAll('.conv-item').forEach(btn => {
    btn.addEventListener('click', () => {
      const idx = Number(btn.dataset.conv);
      void navigate(idx, 1, null, false);
      if (searchInput && searchInput.value.trim() && searchScope === 'current') {
        void runSearch();
      }
    });
  });
  if (convFilter) {
    convFilter.addEventListener('input', () => {
      const q = convFilter.value.trim().toLowerCase();
      document.querySelectorAll('.conv-item').forEach(btn => {
        const name = (btn.dataset.name || '').toLowerCase();
        btn.hidden = Boolean(q) && !name.includes(q);
      });
    });
  }
  drawerBtn?.addEventListener('click', () => {
    if (app && app.classList.contains('is-drawer-open')) closeDrawer();
    else openDrawer();
  });
  backdrop?.addEventListener('click', closeDrawer);

  prevBtn?.addEventListener('click', () => { void navigate(currentConv, currentPage - 1, null, false); });
  nextBtn?.addEventListener('click', () => { void navigate(currentConv, currentPage + 1, null, false); });
  pageSelect?.addEventListener('change', () => { void navigate(currentConv, Number(pageSelect.value), null, false); });

  const closeLightbox = () => {
    if (lightbox) lightbox.hidden = true;
    if (lightboxImg) lightboxImg.removeAttribute('src');
  };
  lightboxClose?.addEventListener('click', closeLightbox);
  lightbox?.addEventListener('click', e => { if (e.target === lightbox) closeLightbox(); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && lightbox && !lightbox.hidden) closeLightbox();
  });

  if (stream) {
    stream.addEventListener('click', e => {
      const jump = e.target instanceof Element ? e.target.closest('a[data-jump-msg]') : null;
      if (jump) {
        e.preventDefault();
        const convIdx = Number(jump.getAttribute('data-jump-conv'));
        const pageNum = Number(jump.getAttribute('data-jump-page'));
        const msgId = jump.getAttribute('data-jump-msg');
        if (msgId) void navigate(convIdx, pageNum, msgId, false);
        return;
      }
      const imgLink = e.target instanceof Element ? e.target.closest('a[data-lightbox]') : null;
      if (imgLink && lightbox && lightboxImg && lightboxOpen) {
        e.preventDefault();
        const src = imgLink.getAttribute('data-lightbox') || '';
        lightboxImg.src = src;
        lightboxOpen.href = src;
        lightbox.hidden = false;
      }
    });
  }

  const cleanupPrint = () => {
    document.body.classList.remove('is-printing');
    if (printRoot) printRoot.innerHTML = '';
    if (printBtn) { printBtn.disabled = false; printBtn.textContent = '打印 / 存 PDF'; }
  };
  let printBusy = false;
  const runPrint = async () => {
    if (printBusy || !printRoot) return;
    const conv = convs[currentConv];
    if (!conv) { window.print(); return; }
    if (conv.count > 3000 && typeof window.confirm === 'function') {
      const ok = window.confirm('当前会话共 ' + conv.count + ' 条消息，生成全量打印视图可能需要数秒，是否继续？');
      if (!ok) return;
    }
    printBusy = true;
    if (printBtn) { printBtn.disabled = true; printBtn.textContent = '正在准备打印…'; }
    try {
      const pages = Math.max(1, Number(conv.pages || 1));
      const parts = [];
      for (let p = 1; p <= pages; p++) {
        parts.push(await loadPageHtml(currentConv, p));
      }
      const header = document.createElement('header');
      header.className = 'lj-print-header';
      const h1 = document.createElement('h1');
      h1.textContent = conv.name || META.title || '聊天记录';
      const metaP = document.createElement('p');
      const range = conv.first_at && conv.last_at
        ? (formatDate(conv.first_at) === formatDate(conv.last_at)
            ? formatDate(conv.first_at)
            : formatDate(conv.first_at) + ' 至 ' + formatDate(conv.last_at))
        : '';
      metaP.textContent = (range ? range + ' · ' : '') + conv.count + ' 条消息 · 离线打印视图';
      header.appendChild(h1);
      header.appendChild(metaP);
      const body = document.createElement('div');
      body.className = 'export-doc-body';
      body.innerHTML = parts.join('');
      body.querySelectorAll('details.offline-mf-details').forEach(el => { el.open = true; });
      const imgs = Array.from(body.querySelectorAll('img'));
      imgs.forEach(img => { img.loading = 'eager'; });
      printRoot.replaceChildren(header, body);
      document.body.classList.add('is-printing');
      if (imgs.length > 0) {
        const waitAll = Promise.all(imgs.map(img => (
          typeof img.decode === 'function' ? img.decode().catch(() => {}) : Promise.resolve()
        )));
        await Promise.race([waitAll, new Promise(r => setTimeout(r, 4000))]);
      }
      let fallbackTimer = null;
      const onAfter = () => {
        window.removeEventListener('afterprint', onAfter);
        if (fallbackTimer !== null) {
          clearTimeout(fallbackTimer);
          fallbackTimer = null;
        }
        printBusy = false;
        cleanupPrint();
      };
      window.addEventListener('afterprint', onAfter);
      window.print();
      fallbackTimer = setTimeout(() => {
        fallbackTimer = null;
        if (printBusy) {
          window.removeEventListener('afterprint', onAfter);
          printBusy = false;
          cleanupPrint();
        }
      }, 60000);
    } catch {
      printBusy = false;
      cleanupPrint();
      showUnzipHint();
    }
  };
  printBtn?.addEventListener('click', () => { void runPrint(); });

  updateHeaderAndPager();
})();
"""

_TIMEZONE = timezone(timedelta(hours=8))
_DATE_GAP_SECONDS = 5 * 60
_PAGE_SIZE = 500
_KINDS = {"image": "图片", "emoji": "表情", "audio": "语音", "video": "视频", "file": "文件"}
_ITEM_LABELS = {
    "text": "文本",
    "image": "图片",
    "video": "视频",
    "voice": "语音",
    "link": "链接",
    "file": "文件",
    "record": "聊天记录",
    "sticker": "动画表情",
    "unknown": "消息",
}
_QUOTED_LABELS = {
    "merged_forward": "聊天记录",
    "record": "聊天记录",
    "file": "文件",
    "link": "链接",
    "quote": "引用",
    "miniprogram": "小程序",
    "channel": "视频号",
    "location": "位置",
    "business_card": "名片",
}
_CARD_BADGE_LABELS = {
    "link": "链接",
    "miniprogram": "小程序",
    "channel": "视频号",
    "location": "位置",
    "business_card": "名片",
    "transfer": "转账",
    "redpacket": "红包",
    "group_payment": "群收款",
    "voip": "通话",
    "pat": "拍一拍",
    "card": "消息卡片",
}
_TYPES = {"text": 0, "image": 1, "audio": 2, "video": 3, "file": 4, "emoji": 5,
          "link": 7, "quote": 25, "system": 80, "unknown": 99}
_CARD_TYPES = {"link": 7, "file": 4, "location": 8, "transfer": 21, "red_packet": 20,
               "merged_forward": 26, "record": 26, "mini_program": 24, "miniprogram": 24,
               "video_channel": 24, "quote": 25, "channel": 24, "redpacket": 20, "pat": 22,
               "voip": 23, "business_card": 27}
_EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
               "image/webp": ".webp", "audio/wav": ".wav", "audio/mpeg": ".mp3",
               "video/mp4": ".mp4", "video/quicktime": ".mov", "application/pdf": ".pdf",
               "text/plain": ".txt", "application/zip": ".zip",
               "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
               "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx"}
_DOCUMENT_EXTENSIONS = set(_EXTENSIONS.values()) | {
    ".sql", ".csv", ".tsv", ".md", ".log", ".json", ".jsonl", ".yaml", ".yml", ".ini",
    ".doc", ".xls", ".ppt", ".rtf", ".odt", ".ods", ".odp", ".jpeg",
    ".7z", ".rar", ".tar", ".gz",
}
_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])", re.IGNORECASE)


def _text(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _json(value: object) -> str:
    # Safe when embedded in classic <script> tags; never interpolate raw '<' or line separators.
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _stem(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def _url(value: str) -> str:
    return "/".join(quote(part, safe="") for part in value.split("/"))


def _safe_http_url(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        return None
    if any(ord(ch) < 32 for ch in value):
        return None
    try:
        parsed = urlsplit(value.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return value.strip()


def _document_path(directory: Path, stem: str, name: str, fallback_suffix: str) -> Path:
    suffix = Path(name).suffix
    if suffix.lower() not in _DOCUMENT_EXTENSIONS:
        return directory / f"{stem}{fallback_suffix}"
    if (_INVALID_FILENAME.search(name) or len(name.encode("utf-8")) > 255
            or _WINDOWS_DEVICE.fullmatch(name.split(".", 1)[0].rstrip())):
        return directory / f"{stem}{suffix}"
    return directory / stem / name


@cache
def _transcript_style() -> str:
    return Path(__file__).with_name("transcript.css").read_text(encoding="utf-8")


def _card(row: sqlite3.Row) -> dict[str, object]:
    raw = row["app_card_json"]
    if not raw:
        return {}
    try:
        value: object = json.loads(str(raw))
        return cast(dict[str, object], value) if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def _format_stamp(timestamp: object) -> str:
    if not isinstance(timestamp, int) or timestamp <= 0:
        return ""
    return datetime.fromtimestamp(timestamp, _TIMEZONE).strftime("%Y-%m-%d %H:%M")


def _quoted_card_summary(quoted: object) -> str | None:
    if not isinstance(quoted, dict):
        return None
    qcard = cast(dict[str, object], quoted)
    kind = str(qcard.get("kind") or "")
    label = _QUOTED_LABELS.get(kind)
    if label is None:
        return None
    title = str(qcard.get("title") or "").strip() or label
    if kind in {"merged_forward", "record"}:
        total = qcard.get("item_total")
        if isinstance(total, int) and total > 0:
            return f"[{label}] {title} · {total}条"
    return f"[{label}] {title}"


def _entry_sender(entry: dict[str, object]) -> str:
    sender = str(
        entry.get("sender")
        or entry.get("sender_display_name")
        or entry.get("sender_name")
        or ""
    ).strip()
    source_desc = str(entry.get("source_desc") or "").strip()
    if sender and source_desc:
        return f"{sender}{source_desc}"
    return sender or source_desc


def _entry_summary_text(entry: dict[str, object]) -> str:
    kind = str(entry.get("kind") or "text")
    text = str(
        entry.get("text")
        or entry.get("content")
        or entry.get("content_text")
        or entry.get("file_name")
        or entry.get("title")
        or ""
    ).strip()
    if kind == "text":
        return text or "[文本]"
    if kind == "record":
        nested = entry.get("nested")
        nested_title = (
            str(entry.get("file_name") or "").strip()
            or (
                str(cast(dict[str, object], nested).get("title") or "").strip()
                if isinstance(nested, dict)
                else ""
            )
        )
        return f"[聊天记录] {nested_title}" if nested_title else "[聊天记录]"
    label = f"[{_ITEM_LABELS.get(kind, '消息')}]"
    return f"{label} {text}" if text else label


def _entry_attachment_keys(entry: dict[str, object]) -> tuple[str, ...]:
    keys: list[str] = []
    att_id = entry.get("attachment_id")
    if isinstance(att_id, str) and att_id:
        keys.append(att_id)
    remote_media = entry.get("remote_media")
    if isinstance(remote_media, dict):
        blob_id = cast(dict[str, object], remote_media).get("blob_id")
        if isinstance(blob_id, str) and blob_id and blob_id not in keys:
            keys.append(blob_id)
    return tuple(keys)


def _merged_forward_html(
    card: dict[str, object],
    attachments_by_id: dict[str, str],
    used_attachment_ids: set[str],
    *,
    fallback_text: str = "",
    depth: int = 0,
) -> str:
    if depth > 3:
        return ""
    title = str(card.get("title") or "").strip() or "聊天记录"
    raw_items = card.get("items")
    items = (
        [cast(dict[str, object], item) for item in cast(list[object], raw_items) if isinstance(item, dict)]
        if isinstance(raw_items, list)
        else []
    )
    total_raw = card.get("item_total")
    total = total_raw if isinstance(total_raw, int) and total_raw >= len(items) else len(items)

    def render_items(entries: list[dict[str, object]], level: int) -> str:
        parts: list[str] = []
        for entry in entries:
            sender = _entry_sender(entry)
            stamp = _format_stamp(entry.get("created_at"))
            nested = entry.get("nested")
            if isinstance(nested, dict) and level < 3:
                nested_card = cast(dict[str, object], nested)
                nested_title = (
                    str(entry.get("file_name") or "").strip()
                    or str(nested_card.get("title") or "").strip()
                    or "聊天记录"
                )
                nested_items_raw = nested_card.get("items")
                nested_entries = (
                    [
                        cast(dict[str, object], item)
                        for item in cast(list[object], nested_items_raw)
                        if isinstance(item, dict)
                    ]
                    if isinstance(nested_items_raw, list)
                    else []
                )
                nested_total = nested_card.get("item_total")
                nested_count = (
                    nested_total
                    if isinstance(nested_total, int) and nested_total >= len(nested_entries)
                    else len(nested_entries)
                )
                meta_html = (
                    f'<div class="offline-mf-item-meta"><strong>{_text(sender or "成员")}</strong>'
                    f'{"<span>" + _text(stamp) + "</span>" if stamp else ""}</div>'
                    if sender or stamp
                    else ""
                )
                inner = render_items(nested_entries, level + 1)
                parts.append(
                    f'<div class="offline-mf-item">{meta_html}'
                    f'<details class="offline-mf-nested"><summary>聊天记录 · {_text(nested_title)}'
                    f'（{nested_count} 条）</summary><div class="offline-mf-items">{inner}</div></details></div>'
                )
                continue

            matched_media = ""
            for key in _entry_attachment_keys(entry):
                if key in attachments_by_id:
                    matched_media = attachments_by_id[key]
                    used_attachment_ids.add(key)
                    break

            kind = str(entry.get("kind") or "text")
            raw_text = str(
                entry.get("text")
                or entry.get("content")
                or entry.get("content_text")
                or ""
            ).strip()
            if matched_media and kind in {"image", "sticker", "video", "voice", "file"}:
                text_html = f'<p class="offline-mf-item-text">{_text(raw_text)}</p>' if raw_text else ""
            else:
                text_html = f'<p class="offline-mf-item-text">{_text(_entry_summary_text(entry))}</p>'

            reply_html = ""
            raw_reply = entry.get("reply")
            if isinstance(raw_reply, dict):
                reply_card = cast(dict[str, object], raw_reply)
                reply_sub = str(reply_card.get("subtitle") or reply_card.get("title") or "").strip()
                if reply_sub:
                    reply_html = f'<div class="offline-reply is-static">引用：{_text(reply_sub)}</div>'

            meta_html = (
                f'<div class="offline-mf-item-meta"><strong>{_text(sender or "成员")}</strong>'
                f'{"<span>" + _text(stamp) + "</span>" if stamp else ""}</div>'
                if sender or stamp
                else ""
            )
            parts.append(f'<div class="offline-mf-item">{meta_html}{text_html}{matched_media}{reply_html}</div>')
        return "".join(parts)

    items_html = render_items(items, depth)
    leftover_html = "".join(
        rendered for att_id, rendered in attachments_by_id.items() if att_id not in used_attachment_ids
    )
    if not items_html and fallback_text:
        items_html = f'<p class="offline-mf-item-text">{_text(fallback_text)}</p>'
    if total > len(items):
        items_html += f'<p class="offline-mf-more">归档仅保留前 {len(items)} 条，原记录共 {total} 条。</p>'
    elif not items and not fallback_text and not leftover_html:
        items_html = '<p class="offline-mf-more">归档未保留此条聊天记录的明细。</p>'

    preview_lines: list[str] = []
    for entry in items[:4]:
        sender = _entry_sender(entry)
        summary = _entry_summary_text(entry)
        line = f"{sender}：{summary}" if sender else summary
        preview_lines.append(f"<p>{_text(line)}</p>")
    if not preview_lines and fallback_text:
        for raw_line in fallback_text.splitlines()[:4]:
            if raw_line.strip():
                preview_lines.append(f"<p>{_text(raw_line.strip())}</p>")

    preview_block = f'<div class="offline-mf-preview">{"".join(preview_lines)}</div>' if preview_lines else ""
    count_label = f"{total} 条" if total > 0 else "聊天记录"
    summary_label = f"展开完整聊天记录（{total} 条）" if total > 0 else "展开聊天记录"
    return (
        '<div class="offline-mf">'
        f'<div class="offline-mf-head"><strong class="offline-mf-title">{_text(title)}</strong>'
        f'<span class="offline-mf-badge">聊天记录 · {_text(count_label)}</span></div>'
        f'{preview_block}'
        f'<details class="offline-mf-details"><summary>{_text(summary_label)}</summary>'
        f'<div class="offline-mf-items">{items_html}{leftover_html}</div></details>'
        '</div>'
    )


def _simple_card_html(card: dict[str, object]) -> str:
    if not card:
        return ""
    kind = str(card.get("kind") or "")
    badge = _CARD_BADGE_LABELS.get(kind, "消息卡片")
    title = str(card.get("title") or card.get("transfer_amount") or "").strip() or badge
    subtitle = str(
        card.get("subtitle")
        or card.get("description")
        or card.get("transfer_memo")
        or card.get("source_name")
        or ""
    ).strip()
    url = _safe_http_url(card.get("url"))
    title_html = (
        f'<a class="offline-card-title" href="{_text(url)}" target="_blank" rel="noopener noreferrer">{_text(title)}</a>'
        if url is not None
        else f'<strong class="offline-card-title">{_text(title)}</strong>'
    )
    sub_html = f'<p class="offline-card-sub">{_text(subtitle)}</p>' if subtitle else ""
    return f'<div class="offline-card"><span class="offline-card-badge">{_text(badge)}</span>{title_html}{sub_html}</div>'


def _offline_file(name: str, *, relative_path: str | None = None, status: str = "") -> str:
    path = "" if relative_path is None else _url(relative_path)
    action = (
        f'<a class="offline-file-save" href="{path}" target="_blank" rel="noopener noreferrer" '
        f'download="{_text(name)}">打开或另存</a>'
        f'<details><summary>包内位置</summary><code>{_text(relative_path)}</code></details>'
        if relative_path is not None
        else f'<small>{_text(status)}</small>'
    )
    return f'<div class="offline-file"><strong>{_text(name)}</strong>{action}</div>'


class HtmlBundleWriter:
    """One message/page at a time; membership and search are spooled in SQLite."""

    def __init__(self, connection: sqlite3.Connection, root: Path, scope: HtmlScope,
                 *, media_root: Path | None, resolve_media: Callable[[str, str], str | None] | None,
                 allow_source_media_decode: bool = True,
                 decode_source_image: Callable[[Path], bytes | None] | None = None) -> None:
        self.connection = connection
        self.root = root
        self.scope = scope
        self.media_root = media_root.resolve() if media_root is not None else None
        self.resolve_media = resolve_media
        self.allow_source_media_decode = allow_source_media_decode
        self.decode_source_image = decode_source_image
        for folder in ("附件", "ChatLab"):
            (root / folder).mkdir(exist_ok=True)
        self.spool = sqlite3.connect(root / ".index.sqlite")
        self.spool.execute(
            "CREATE TABLE search (conv_idx INTEGER, page INTEGER, dom_id TEXT, sender TEXT, text TEXT, timestamp INTEGER)"
        )
        self.spool.execute("CREATE TABLE assets (source TEXT PRIMARY KEY, path TEXT, mime TEXT, representation TEXT)")
        self.conversations: list[dict[str, object]] = []
        self.conversation: str | None = None
        self.conv_index = -1
        self.conv_stem = ""
        self.conv_name = ""
        self.page_buffer: io.StringIO | None = None
        self.data: TextIO | None = None
        self.page_number = 0
        self.page_count = 0
        self.message_count = 0
        self.previous_message_at: datetime | None = None
        self.report = {"included": 0, "missing": 0, "excluded": 0}
        self._first_page_file = root / ".first-page.html"
        order = ", ".join(MESSAGE_ORDER_COLUMNS)
        self.connection.execute(
            "CREATE TEMP TABLE offline_reply_pages AS "
            f"SELECT id, (ROW_NUMBER() OVER (PARTITION BY conversation_id ORDER BY {order}) - 1) / ? + 1 AS page "
            "FROM messages",
            (_PAGE_SIZE,),
        )
        self.connection.execute("CREATE UNIQUE INDEX offline_reply_page_id ON offline_reply_pages(id)")

    def __enter__(self) -> HtmlBundleWriter:
        return self

    def __exit__(self, *_args: object) -> None:
        if self.page_buffer is not None:
            self.page_buffer.close()
            self.page_buffer = None
        if self.data is not None:
            self.data.close()
            self.data = None
        self.spool.close()
        (self.root / ".index.sqlite").unlink(missing_ok=True)
        self._first_page_file.unlink(missing_ok=True)

    def _close_conversation(self) -> None:
        if self.page_buffer is not None:
            self._close_page()
        if self.data is not None:
            self.data.close()
            self.data = None

    def _open_page(self) -> None:
        self.page_number += 1
        self.page_count = 0
        self.previous_message_at = None
        self.page_buffer = io.StringIO()
        self.conversations[self.conv_index]["pages"] = self.page_number

    def _close_page(self) -> None:
        assert self.page_buffer is not None
        chunk_html = self.page_buffer.getvalue()
        self.page_buffer.close()
        self.page_buffer = None
        if self.conv_index == 0 and self.page_number == 1:
            self._first_page_file.write_text(chunk_html, encoding="utf-8")
        else:
            pages_dir = self.root / "data" / "pages"
            pages_dir.mkdir(parents=True, exist_ok=True)
            page_file = pages_dir / f"{self.conv_stem}-{self.page_number}.js"
            page_file.write_text("window.__LJ_PAGE__=" + _json(chunk_html) + ";", encoding="utf-8")

    def add(self, row: sqlite3.Row) -> None:
        conversation = str(row["conversation_id"])
        timestamp = int(row["created_at"])
        if conversation != self.conversation:
            self._close_conversation()
            self.conversation = conversation
            self.conv_index += 1
            self.conv_stem = _stem(conversation)
            meta = self.connection.execute(
                "SELECT display_name, is_group, conversation_uid FROM conversations WHERE id=? AND source_account_id=?",
                (conversation, self.scope.account_id),
            ).fetchone()
            self.conv_name = str(meta["display_name"]) if meta else "聊天记录"
            self.conversations.append(
                {
                    "idx": self.conv_index,
                    "stem": self.conv_stem,
                    "name": self.conv_name,
                    "is_group": bool(meta["is_group"]) if meta and meta["is_group"] is not None else False,
                    "pages": 0,
                    "count": 0,
                    "first_at": timestamp,
                    "last_at": timestamp,
                }
            )
            self.page_number = 0
            self.data = (self.root / "ChatLab" / f"{self.conv_stem}.jsonl").open("w", encoding="utf-8")
            metadata: dict[str, object] = {
                "name": self.conv_name,
                "platform": "wechat",
                "type": "group" if meta and meta["is_group"] else "private",
            }
            if meta and meta["is_group"] and meta["conversation_uid"]:
                metadata["groupId"] = str(meta["conversation_uid"])
            owners = self.connection.execute(
                "SELECT DISTINCT sender_uid FROM messages WHERE conversation_id=? AND is_self=1 AND sender_uid<>'' LIMIT 2",
                (conversation,),
            ).fetchall()
            if len(owners) == 1:
                metadata["ownerId"] = str(owners[0][0])
            self.data.write(
                _json(
                    {
                        "_type": "header",
                        "chatlab": {
                            "version": "0.0.2",
                            "exportedAt": int(datetime.now(UTC).timestamp()),
                            "generator": "chat-archive",
                        },
                        "meta": metadata,
                    }
                )
                + "\n"
            )
            self._open_page()
        elif self.page_count == _PAGE_SIZE:
            self._close_page()
            self._open_page()

        assert self.page_buffer is not None and self.data is not None
        sender = str(row["sender_uid"] or "unknown")
        name = str(row["sender_display_name"] or ("我" if row["is_self"] else "未知发送人"))
        card = _card(row)
        message: dict[str, object] = {
            "_type": "message",
            "sender": sender,
            "accountName": name,
            "timestamp": timestamp,
            "type": _CARD_TYPES.get(str(card.get("kind")), _TYPES.get(str(row["message_type"]), 99)),
            "content": str(row["content_text"] or ""),
        }
        if row["source_message_id"]:
            message["platformMessageId"] = str(row["source_message_id"])
        if row["reply_to_id"]:
            reply = self.connection.execute(
                "SELECT source_message_id FROM messages WHERE id=? AND source_account_id=? AND conversation_id=?",
                (row["reply_to_id"], self.scope.account_id, conversation),
            ).fetchone()
            if reply and reply[0]:
                message["replyToMessageId"] = str(reply[0])
        self.data.write(_json(message) + "\n")

        dom_id = f"m-{_stem(str(row['id']))}"
        self._write_message(row, dom_id, name, card, datetime.fromtimestamp(timestamp, _TIMEZONE))

        search_text = str(row["content_text"] or "")
        if str(card.get("kind") or "") == "quote":
            subtitle = str(card.get("subtitle") or "")
            body = str(card.get("title") or "")
            combined = " ".join(part for part in (body, subtitle) if part).strip()
            if combined:
                search_text = combined
        self.spool.execute(
            "INSERT INTO search VALUES(?,?,?,?,?,?)",
            (self.conv_index, self.page_number, dom_id, name, search_text, timestamp),
        )
        conv_meta = self.conversations[self.conv_index]
        conv_meta["count"] = int(cast(int, conv_meta["count"])) + 1
        conv_meta["last_at"] = timestamp
        self.page_count += 1
        self.message_count += 1

    def _write_message(
        self, row: sqlite3.Row, dom_id: str, name: str, card: dict[str, object], when: datetime
    ) -> None:
        assert self.page_buffer is not None
        out = self.page_buffer
        stamp = when.strftime("%Y-%m-%d %H:%M:%S")
        out.write(f'<div class="export-doc-row" id="{dom_id}" title="{_text(name)} · {stamp} UTC+8">')
        previous = self.previous_message_at
        if (
            previous is None
            or when.date() != previous.date()
            or (when - previous).total_seconds() >= _DATE_GAP_SECONDS
        ):
            out.write(f'<div class="date-chip">{when.year}年{when.month}月{when.day}日 {when:%H:%M}</div>')
        self.previous_message_at = when

        is_system = row["message_type"] == "system"
        is_self = row["is_self"] == 1
        avatar = (
            f'<span class="avatar-badge is-sm" aria-hidden="true">'
            f'{_text(name.strip()[:1] or "?")}</span>'
        )
        kind = str(card.get("kind") or "")
        attachments = self.connection.execute(
            "SELECT id,kind,cache_path,thumb_cache_path,cache_status,mime_type,file_name "
            "FROM attachments WHERE message_id=? ORDER BY id",
            (row["id"],),
        ).fetchall()
        content = str(row["content_text"] or "")
        file_title = str(card.get("title") or "文件")
        is_file = kind == "file" or row["message_type"] == "file"
        is_record = kind in {"merged_forward", "record"}

        if is_system:
            sys_text = content or str(card.get("title") or "")
            out.write(
                '<article class="msg-system-row"><span aria-hidden="true"></span>'
                f'<p class="msg-text">{_text(sys_text)}</p>'
                '<span aria-hidden="true"></span></article>'
            )
            out.write("</div>")
            return

        rendered_attachments: dict[str, str] = {}
        for attachment in attachments:
            rendered_attachments[str(attachment["id"])] = self._attachment(
                attachment, file_title=file_title
            )

        variant = " is-self" if is_self else " is-unattributed" if row["is_self"] is None else ""
        out.write(f'<article class="msg-row{variant}">')
        if not is_self and row["is_self"] is not None:
            out.write(avatar)
        out.write('<div class="msg-content">')
        if not is_self:
            out.write(f'<strong class="msg-sender">{_text(name)}</strong>')

        bubble_class = "msg-bubble has-tail"
        if is_record:
            bubble_class += " has-merged-forward"
        body = ""
        if not is_record:
            body = str(card.get("title") or "") if kind == "quote" and "title" in card else content
            if is_file and (not body or body == "[文件]" or body.startswith("[文件] ")):
                body = ""
            elif rendered_attachments and body.strip() in {"[图片]", "[表情]", "[动画表情]", "[视频]", "[语音]"}:
                body = ""
            if is_file and not body:
                bubble_class += " has-file-card"
        out.write(f'<div class="{bubble_class}">')

        if is_record:
            used_ids: set[str] = set()
            out.write(
                _merged_forward_html(
                    card,
                    rendered_attachments,
                    used_ids,
                    fallback_text=content,
                )
            )
        else:
            if kind in _CARD_BADGE_LABELS and card:
                out.write(_simple_card_html(card))
            elif body:
                out.write(f'<p class="msg-text">{_text(body)}</p>')
            elif not is_file and not attachments and card:
                out.write(_simple_card_html(card))
            if is_file and not any(item["kind"] == "file" for item in attachments):
                out.write(_offline_file(file_title, status="文件未包含在导出包中"))
            for rendered in rendered_attachments.values():
                out.write(rendered)

        out.write("</div>")
        if kind == "quote" or row["reply_to_id"]:
            out.write(self._reply_html(row, card if kind == "quote" else {}))
        out.write("</div>")
        if is_self:
            out.write(avatar)
        out.write("</article></div>")

    def _reply_html(self, row: sqlite3.Row, card: dict[str, object]) -> str:
        reply_id = row["reply_to_id"]
        original = (
            self.connection.execute(
                "SELECT m.sender_display_name, m.is_self, m.content_text, p.page "
                "FROM messages m JOIN offline_reply_pages p ON p.id=m.id "
                "WHERE m.id=? AND m.source_account_id=? AND m.conversation_id=?",
                (reply_id, self.scope.account_id, row["conversation_id"]),
            ).fetchone()
            if reply_id
            else None
        )
        subtitle = str(card.get("subtitle") or "").strip()
        quoted_summary = _quoted_card_summary(card.get("quoted"))
        if original is None:
            if quoted_summary is not None:
                speaker = ""
                q_title = (
                    str(cast(dict[str, object], card["quoted"]).get("title") or "").strip()
                    if isinstance(card.get("quoted"), dict)
                    else ""
                )
                suffix = f"：{q_title}"
                if q_title and subtitle.endswith(suffix):
                    speaker = subtitle[: -len(suffix)].strip()
                display = f"{speaker}：{quoted_summary}" if speaker else quoted_summary
            else:
                display = subtitle
            text = f"<span>{_text(display[:160])}</span>" if display else ""
            return f'<div class="offline-reply is-static">{text}<small>原消息未包含在本次导出</small></div>'

        orig_sender = str(
            original["sender_display_name"] or ("我" if original["is_self"] == 1 else "")
        ).strip()
        orig_body = quoted_summary or str(original["content_text"] or "").strip()
        if orig_sender and orig_body:
            label = f"{orig_sender}：{orig_body}"
        else:
            label = subtitle or orig_body or orig_sender or "查看原消息"
        target_dom = f"m-{_stem(str(reply_id))}"
        target_page = int(original["page"])
        return (
            f'<a class="offline-reply" href="#{target_dom}" '
            f'data-jump-conv="{self.conv_index}" data-jump-page="{target_page}" '
            f'data-jump-msg="{target_dom}">{_text(label[:160])}</a>'
        )

    def _target(self, cache_path: str | None) -> Path | None:
        if self.media_root is None or not cache_path:
            return None
        relative = Path(cache_path)
        if relative.is_absolute() or ".." in relative.parts:
            return None
        path = (self.media_root / relative).resolve()
        return path if path.is_relative_to(self.media_root) and path.is_file() else None

    def _attachment(self, row: sqlite3.Row, *, file_title: str) -> str:
        kind = str(row["kind"])
        identifier = str(row["id"])
        file_name = str(row["file_name"] or (file_title if kind == "file" else "打开附件"))
        selected = kind in self.scope.attachment_kinds
        if not selected:
            self.report["excluded"] += 1
            cover = self._target(row["thumb_cache_path"]) if kind == "video" else None
            if cover is not None:
                target = (
                    self.root
                    / "附件"
                    / f"{_stem(identifier)}-cover{cover.suffix if cover.suffix in {'.jpg', '.png', '.webp'} else '.bin'}"
                )
                shutil.copyfile(cover, target)
                rel = _url(target.relative_to(self.root).as_posix())
                return f'<img alt="视频封面" src="{rel}" loading="lazy"><small class="offline-media-note">视频文件未选择</small>'
            return (
                _offline_file(file_name, status="未选择此类附件")
                if kind == "file"
                else f'<small class="offline-media-note">{_KINDS.get(kind, "附件")}未选择携带</small>'
            )
        family = "image" if kind in {"image", "emoji"} else kind
        source = str(row["cache_path"] or row["thumb_cache_path"] or identifier)
        key = _json((family, source, file_name if kind == "file" else None))
        cached = self.spool.execute(
            "SELECT path,mime,representation FROM assets WHERE source=?", (key,)
        ).fetchone()
        if cached is not None and row["cache_status"] in {"ready", "evicted", "discovered"}:
            self.report["included"] += 1
            return self._attachment_link(kind, str(cached[0]), str(cached[1]), file_name, str(cached[2]))
        target = self._target(row["cache_path"]) if row["cache_status"] == "ready" else None
        if target is None and self.resolve_media is not None and row["cache_status"] in {"ready", "evicted", "discovered"}:
            try:
                target = self._target(self.resolve_media(self.scope.account_id, identifier))
            except (ArchiveError, OSError):
                target = None
        if target is None and kind in {"image", "emoji"}:
            target = self._target(row["thumb_cache_path"])
        if target is None:
            self.report["missing"] += 1
            if kind == "file":
                return _offline_file(file_name, status="文件暂不可用")
            return f'<div class="missing">{_KINDS.get(kind, "附件")}没能带上，消息记录已保留。</div>'
        mime = str(row["mime_type"] or "").split(";")[0].lower()
        converted: bytes | None = None
        used_thumbnail = target == self._target(row["thumb_cache_path"])
        with target.open("rb") as probe:
            signature = probe.read(16)
        if kind in {"image", "emoji"}:
            detected = plain_image_format(signature)
            if detected is not None:
                mime = detected[1]
        if signature.startswith(b"RIFF") and signature[8:12] == b"WAVE":
            mime = "audio/wav"
        elif signature.startswith(b"OggS"):
            mime = "audio/ogg"
        elif signature.startswith(b"ID3") or (
            len(signature) > 1 and signature[0] == 255 and signature[1] & 224 == 224
        ):
            mime = "audio/mpeg" if kind == "audio" else mime
        elif signature[4:8] == b"ftyp":
            mime = "video/mp4" if kind == "video" else mime
        if kind != "file" and signature.startswith(b"wxgf"):
            converted = (
                self.decode_source_image(target)
                if self.allow_source_media_decode and self.decode_source_image is not None
                else None
            )
            if converted is None:
                thumbnail = self._target(row["thumb_cache_path"])
                thumbnail_mime: str | None = None
                if thumbnail is not None:
                    with thumbnail.open("rb") as probe:
                        detected = plain_image_format(probe.read(16))
                        if detected is not None:
                            thumbnail_mime = detected[1]
                if thumbnail is not None and thumbnail_mime is not None:
                    target = thumbnail
                    mime = thumbnail_mime
                    used_thumbnail = True
                elif not self.allow_source_media_decode:
                    mime = "image/x-wxgf"
                else:
                    self.report["missing"] += 1
                    return '<div class="missing">微信专用图片暂时无法转换，没能带上。</div>'
            else:
                detected_converted = plain_image_format(converted[:16])
                mime = detected_converted[1] if detected_converted is not None else "image/png"

        suffix = ".wxgf" if mime == "image/x-wxgf" else _EXTENSIONS.get(mime, ".bin")
        directory = self.root / "附件"
        stem = _stem(identifier)
        destination = (
            _document_path(directory, stem, file_name, suffix)
            if kind == "file"
            else directory / f"{stem}{suffix}"
        )
        try:
            if destination.parent != directory:
                destination.parent.mkdir(exist_ok=True)
            if converted is None:
                shutil.copyfile(target, destination)
            else:
                destination.write_bytes(converted)
        except OSError:
            self.report["missing"] += 1
            return (
                _offline_file(file_name, status="文件读取失败")
                if kind == "file"
                else '<div class="missing">附件读取失败，没能带上。</div>'
            )
        self.report["included"] += 1
        relative_path = destination.relative_to(self.root).as_posix()
        representation = (
            "thumbnail"
            if used_thumbnail
            else "wxgf_animated"
            if converted is not None and mime in {"image/webp", "image/gif"}
            else "png_static"
            if converted is not None
            else "original"
        )
        self.spool.execute(
            "INSERT OR REPLACE INTO assets VALUES(?,?,?,?)",
            (key, relative_path, mime, representation),
        )
        return self._attachment_link(kind, relative_path, mime, file_name, representation)

    @staticmethod
    def _attachment_link(
        kind: str, relative_path: str, mime: str, file_name: str, representation: str
    ) -> str:
        path = _url(relative_path)
        if kind in {"image", "emoji"} and mime in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
            note = (
                '<small class="offline-media-note">微信专用图片已转为 PNG；动画仅保留静态画面。</small>'
                if representation == "png_static"
                else '<small class="offline-media-note">仅携带缩略图。</small>'
                if representation == "thumbnail"
                else ""
            )
            return (
                f'<a class="offline-img-link" href="{path}" data-lightbox="{path}" '
                f'target="_blank" rel="noreferrer"><img src="{path}" alt="图片，点击放大" loading="lazy"></a>{note}'
            )
        if kind == "audio":
            return f'<audio controls preload="none" src="{path}"></audio>'
        if kind == "video":
            return f'<video controls preload="none" src="{path}"></video>'
        if kind == "file":
            return _offline_file(file_name, relative_path=relative_path)
        return f'<a href="{path}" download="{_text(file_name)}">{_text(file_name)}</a>'

    def _build_search_index(self) -> tuple[list[list[object]] | None, int]:
        cursor = self.spool.execute(
            "SELECT conv_idx, page, dom_id, sender, text, timestamp FROM search"
        )
        if self.message_count <= _PAGE_SIZE:
            return [list(row) for row in cursor.fetchall()], 0
        search_dir = self.root / "data" / "search"
        search_dir.mkdir(parents=True, exist_ok=True)
        part = 0
        while rows := cursor.fetchmany(_PAGE_SIZE):
            (search_dir / f"{part}.js").write_text(
                "window.__LJ_SEARCH_CHUNK__=" + _json([list(row) for row in rows]) + ";",
                encoding="utf-8",
            )
            part += 1
        return None, part

    def finish(self) -> None:
        self._close_conversation()
        self.spool.commit()
        (self.root / "report.json").write_text(
            _json({**self.report, "message_count": self.message_count}), encoding="utf-8"
        )
        inline_search, search_parts = self._build_search_index()

        multi = len(self.conversations) > 1
        first_conv = self.conversations[0] if self.conversations else None
        raw_title = (self.scope.title or "").strip()
        doc_title = (
            raw_title
            if raw_title and raw_title != "聊天记录"
            else (
                str(first_conv["name"])
                if first_conv is not None and not multi
                else "聊天记录"
            )
        )
        total_convs = len(self.conversations)

        meta_payload: dict[str, object] = {
            "title": doc_title,
            "pageSize": _PAGE_SIZE,
            "totalMessages": self.message_count,
            "searchParts": search_parts,
            "conversations": self.conversations,
        }
        if inline_search is not None:
            meta_payload["inlineSearch"] = inline_search

        style = _transcript_style() + _READER_STYLE
        with (self.root / "打开聊天记录.html").open("w", encoding="utf-8") as stream:
            stream.write(
                '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<meta name="referrer" content="no-referrer">'
                f'<title>{_text(doc_title)}</title><style>{style}</style></head><body>'
                '<div id="unzip-banner" class="unzip-banner" hidden>'
                '部分图片、附件或分页数据未能加载，请先将压缩包完整解压到同一文件夹后再打开此网页。'
                '</div>'
                f'<div id="reader-app" class="reader-app{" is-single" if not multi else ""}">'
            )
            if multi:
                stream.write(
                    '<div id="sidebar-backdrop" class="sidebar-backdrop" hidden></div>'
                    '<aside class="reader-sidebar" aria-label="会话列表">'
                    f'<div class="sidebar-head"><h1>{_text(doc_title)}</h1>'
                    f'<p>{total_convs} 个会话 · {self.message_count:,} 条消息</p></div>'
                    '<div class="sidebar-filter-wrap">'
                    '<input id="conv-filter" class="sidebar-filter" type="search" '
                    'aria-label="筛选会话" placeholder="筛选会话…"></div>'
                    '<nav class="conv-list" aria-label="已导出会话">'
                )
                for conv in self.conversations:
                    idx = int(cast(int, conv["idx"]))
                    cname = str(conv["name"])
                    ccount = int(cast(int, conv["count"]))
                    glyph = cname.strip()[:1] or "聊"
                    active_cls = " is-active" if idx == 0 else ""
                    aria_cur = "true" if idx == 0 else "false"
                    stream.write(
                        f'<button type="button" class="conv-item{active_cls}" '
                        f'data-conv="{idx}" data-name="{_text(cname)}" aria-current="{aria_cur}" '
                        f'title="{_text(cname)}">'
                        f'<span class="avatar-badge is-sm" aria-hidden="true">{_text(glyph)}</span>'
                        f'<span class="conv-item-meta">'
                        f'<span class="conv-item-name">{_text(cname)}</span>'
                        f'<span class="conv-item-sub">{ccount:,} 条消息</span>'
                        '</span></button>'
                    )
                stream.write("</nav></aside>")

            first_name = str(first_conv["name"]) if first_conv is not None else doc_title
            stream.write(
                '<main class="reader-main">'
                '<header class="reader-topbar">'
                '<div class="topbar-title-group">'
            )
            if multi:
                stream.write(
                    f'<button id="drawer-toggle" class="drawer-toggle" type="button" '
                    f'aria-expanded="false">会话 ({total_convs})</button>'
                )
            stream.write(
                '<div class="topbar-titles">'
                f'<h2 id="chat-title">{_text(first_name)}</h2>'
                f'<small id="chat-subtitle">{self.message_count:,} 条消息 · UTC+8</small>'
                '</div></div>'
                '<div class="search-box">'
                '<input id="chat-search" type="search" aria-label="搜索聊天记录" '
                'placeholder="搜索聊天记录…">'
                '<button id="search-clear" class="search-clear" type="button" '
                'aria-label="清除搜索" hidden>×</button>'
                '</div>'
                '<button id="print-btn" class="pill-btn print-btn" type="button" '
                'aria-label="打印或另存为 PDF">打印 / 存 PDF</button>'
                '</header>'
                '<div id="search-nav-bar" class="search-nav-bar" hidden>'
                '<span id="search-nav-text"></span>'
                '<div class="search-nav-actions">'
                '<button id="search-nav-prev" class="pill-btn" type="button">上一条</button>'
                '<button id="search-nav-next" class="pill-btn" type="button">下一条</button>'
                '<button id="search-nav-list" class="pill-btn" type="button">结果列表</button>'
                '<button id="search-nav-clear" class="pill-btn" type="button">清除</button>'
                '</div></div>'
                '<section id="search-panel" class="search-panel" aria-label="搜索结果" hidden>'
                '<div class="search-panel-head">'
                '<div class="search-scopes">'
            )
            if multi:
                stream.write(
                    '<button type="button" class="pill-btn is-active" data-search-scope="current" aria-pressed="true">当前会话</button>'
                    '<button type="button" class="pill-btn" data-search-scope="all" aria-pressed="false">全部会话</button>'
                )
            stream.write(
                '</div><span id="search-status" class="search-status"></span>'
                '<button id="search-panel-close" class="pill-btn" type="button">收起</button>'
                '</div><div id="search-results" class="search-results"></div></section>'
                '<div id="reader-scroll" class="reader-scroll">'
                '<div id="chat-stream" class="export-doc-body">'
            )
            if self._first_page_file.is_file():
                with self._first_page_file.open("r", encoding="utf-8") as first_page:
                    shutil.copyfileobj(first_page, stream)
            else:
                stream.write('<p class="reader-empty">本次导出范围内没有聊天记录。</p>')
            stream.write(
                '</div></div>'
                '<footer id="reader-pager" class="reader-pager" hidden>'
                '<button id="page-prev" class="pill-btn" type="button">上一页</button>'
                '<label>第 <select id="page-select" aria-label="选择页码"></select> / '
                '<span id="page-total">1</span> 页</label>'
                '<button id="page-next" class="pill-btn" type="button">下一页</button>'
                '</footer></main></div>'
                '<div id="lj-lightbox" class="lightbox" role="dialog" aria-modal="true" aria-label="查看图片" hidden>'
                '<img id="lj-lightbox-img" alt="图片预览">'
                '<div class="lightbox-bar">'
                '<a id="lj-lightbox-open" href="#" target="_blank" rel="noreferrer">在新窗口打开</a>'
                '<button id="lj-lightbox-close" type="button">关闭</button>'
                '</div></div>'
                '<div id="lj-print-root" class="lj-print-root" aria-hidden="true"></div>'
                f'<script>window.__LJ_EXPORT__={_json(meta_payload)};</script>'
                f'<script>{_READER_SCRIPT}</script>'
                '</body></html>'
            )


def write_html_bundle(connection: sqlite3.Connection, root: Path, scope: HtmlScope,
                      chunks: Iterable[list[sqlite3.Row]], *, media_root: Path | None,
                      resolve_media: Callable[[str, str], str | None] | None,
                      on_chunk: Callable[[int], None] | None,
                      on_stage: Callable[[str, int], None] | None = None,
                      allow_source_media_decode: bool = True,
                      decode_source_image: Callable[[Path], bytes | None] | None = None) -> int:
    with HtmlBundleWriter(connection, root, scope, media_root=media_root, resolve_media=resolve_media,
                          allow_source_media_decode=allow_source_media_decode,
                          decode_source_image=decode_source_image) as writer:
        last_report = time.monotonic()
        for chunk in chunks:
            for row in chunk:
                writer.add(row)
                if on_chunk is not None and writer.message_count % 25 == 0 and time.monotonic() - last_report >= 0.5:
                    on_chunk(writer.message_count)
                    last_report = time.monotonic()
            writer.spool.commit()
            if on_chunk is not None:
                on_chunk(writer.message_count)
                last_report = time.monotonic()
        if on_stage is not None:
            on_stage("search", writer.message_count)
        writer.finish()
        return writer.message_count
