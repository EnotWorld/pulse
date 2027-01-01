/* Пульт проектов — клиентская логика дашборда */
(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const PALETTE = ['#a78bfa', '#60a5fa', '#34d399', '#fbbf24', '#22d3ee', '#fb7185', '#f472b6', '#818cf8'];

  const state = {
    days: 30,
    mode: null, // 'local' | 'static'
    data: null,
    staticData: null,
    password: null,
    tableMode: 'ads',
    filter: 'active',
    search: '',
    metrikaMode: 'sources',
    sort: {
      ads: { key: 'impressions', dir: 'desc' },
      campaigns: { key: 'impressions', dir: 'desc' },
    },
    loading: false,
  };

  const charts = { direct: null, metrika: null };

  /* ------------------------------------------------------------------ utils */

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  const intFmt = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 });

  function fmtInt(v) {
    if (v == null || Number.isNaN(Number(v))) return '—';
    return intFmt.format(Math.round(Number(v)));
  }
  function fmtNum(v, digits = 1) {
    if (v == null || Number.isNaN(Number(v))) return '—';
    return new Intl.NumberFormat('ru-RU', { maximumFractionDigits: digits }).format(Number(v));
  }
  function fmtMoney(v) {
    if (v == null || Number.isNaN(Number(v))) return '—';
    const abs = Math.abs(Number(v));
    const digits = abs >= 100 ? 0 : 2;
    return `${new Intl.NumberFormat('ru-RU', { maximumFractionDigits: digits }).format(Number(v))} ₽`;
  }
  function fmtPct(v, digits = 2) {
    if (v == null || Number.isNaN(Number(v))) return '—';
    return `${fmtNum(Number(v), digits)}%`;
  }
  function fmtMs(v) {
    if (v == null) return '—';
    const n = Number(v);
    return n < 1000 ? `${Math.round(n)} мс` : `${(n / 1000).toFixed(2).replace('.', ',')} с`;
  }
  function plural(n, one, few, many) {
    const abs = Math.abs(n) % 100;
    const last = abs % 10;
    if (abs > 10 && abs < 20) return many;
    if (last > 1 && last < 5) return few;
    if (last === 1) return one;
    return many;
  }
  function dayWord(n) { return `${n} ${plural(n, 'день', 'дня', 'дней')}`; }
  function periodText(n) { return `за ${dayWord(n)}`; }
  function fmtInterval(sec) {
    if (sec == null) return '—';
    if (sec < 60) return `${sec} с`;
    const m = sec / 60;
    return Number.isInteger(m) ? `${m} мин` : `${fmtNum(m, 1)} мин`;
  }
  function shortDate(iso) {
    const d = new Date(`${iso}T00:00:00`);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }).replace('.', '');
  }
  function timeAgo(ts) {
    if (!ts) return '—';
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if (diff < 10) return 'только что';
    if (diff < 60) return `${diff} сек назад`;
    if (diff < 3600) return `${Math.floor(diff / 60)} мин назад`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} ч назад`;
    return new Date(ts * 1000).toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' });
  }
  function clockTime(ts, withSeconds = false) {
    if (!ts) return '—';
    const d = new Date(ts * 1000);
    const today = new Date();
    const sameDay = d.toDateString() === today.toDateString();
    const opts = { hour: '2-digit', minute: '2-digit' };
    if (withSeconds) opts.second = '2-digit';
    if (!sameDay) { opts.day = 'numeric'; opts.month = 'short'; }
    return d.toLocaleString('ru-RU', opts).replace(',', '');
  }
  function eventTime(ts) {
    const d = new Date(ts * 1000);
    const sameDay = d.toDateString() === new Date().toDateString();
    if (sameDay) return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }) + ' ' +
      d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  }

  function toast(message, isError = false) {
    const el = $('#toast');
    el.textContent = message;
    el.classList.toggle('error', isError);
    el.classList.add('show');
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove('show'), 3200);
  }

  /* ------------------------------------------------------------------ badges & labels */

  const STATE_RU = {
    ON: 'включена', OFF: 'выключена', SUSPENDED: 'приостановлена',
    ARCHIVED: 'архив', ENDED: 'завершена',
  };
  const STATUS_RU = {
    ACCEPTED: 'принято', MODERATION: 'на модерации', REJECTED: 'отклонено',
    DRAFT: 'черновик', UNKNOWN: 'нет статуса',
  };
  function statusBadge(status) {
    const map = { ACCEPTED: 'b-green', MODERATION: 'b-amber', REJECTED: 'b-red' };
    return `<span class="badge ${map[status] || 'b-gray'}" title="${esc(status || '')}">${esc(STATUS_RU[status] || status || '—')}</span>`;
  }
  function stateBadge(state) {
    if (state === 'REPORT') {
      return '<span class="badge b-green" title="Объявление отсутствует в списке API, но по отчёту Директа идут показы">показы идут</span>';
    }
    if (state === 'REPORT_OLD') {
      return '<span class="badge b-gray" title="Объявление есть в отчёте Директа, но отсутствует в списке API">нет в API</span>';
    }
    const map = { ON: 'b-blue', SUSPENDED: 'b-amber', OFF: 'b-gray', ARCHIVED: 'b-gray', ENDED: 'b-gray' };
    return `<span class="badge ${map[state] || 'b-gray'}" title="${esc(state || '')}">${esc(STATE_RU[state] || state || '—')}</span>`;
  }
  function shortCampaign(name) {
    const parts = String(name || '').split('|').map((s) => s.trim()).filter(Boolean);
    if (!parts.length) return '—';
    const tail = parts[parts.length - 1];
    return tail.length > 26 ? `${tail.slice(0, 25)}…` : tail;
  }
  function groupLabel(group) {
    return { main: 'сайт', city: 'город', land: 'лендинг' }[group] || group;
  }

  function deltaChip(cur, prev, { neutral = false } = {}) {
    if (prev == null || cur == null) return '';
    const p = Number(prev);
    const c = Number(cur);
    if (!p && !c) return '<span class="kpi-delta">0%</span>';
    if (!p && c > 0) {
      return `<span class="kpi-delta ${neutral ? '' : 'up'}">↑ новые</span>`;
    }
    if (!p && c === 0) return '<span class="kpi-delta">0%</span>';
    const diff = ((c - p) / p) * 100;
    if (Math.abs(diff) < 0.05) return '<span class="kpi-delta">0%</span>';
    const cls = neutral ? '' : (diff > 0 ? 'up' : 'down');
    const arrow = diff > 0 ? '↑' : '↓';
    const abs = Math.abs(diff);
    return `<span class="kpi-delta ${cls}">${arrow} ${fmtNum(abs, abs < 10 ? 1 : 0)}%</span>`;
  }

  /* ------------------------------------------------------------------ sparkline */

  let gradSeq = 0;
  function sparkSvg(values, color) {
    const vals = (values || []).map((v) => (v == null ? null : Number(v))).filter((v) => v != null && Number.isFinite(v));
    if (vals.length < 2) return '';
    const w = 108, h = 38, pad = 3;
    const min = Math.min(...vals);
    const max = Math.max(...vals);
    const span = max - min || 1;
    const points = vals.map((v, i) => {
      const x = pad + (i / (vals.length - 1)) * (w - pad * 2);
      const y = h - pad - ((v - min) / span) * (h - pad * 2);
      return [x, y];
    });
    const line = points.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
    const area = `${points[0][0].toFixed(1)},${h} ${line} ${points[points.length - 1][0].toFixed(1)},${h}`;
    const gid = `sg${++gradSeq}`;
    return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">
      <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${color}" stop-opacity="0.32"/>
        <stop offset="100%" stop-color="${color}" stop-opacity="0"/>
      </linearGradient></defs>
      <polygon points="${area}" fill="url(#${gid})"/>
      <polyline points="${line}" fill="none" stroke="${color}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>
    </svg>`;
  }

  /* ------------------------------------------------------------------ header & KPI */

  const KPI_ICONS = {
    shield: '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 4.5 6v5.5c0 4.6 3.1 8 7.5 9.5 4.4-1.5 7.5-4.9 7.5-9.5V6L12 3Z"/><path d="m9 12 2 2 4-4"/></svg>',
    megaphone: '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m3 11 16-6v14L3 13v-2Z"/><path d="M7 14v4a2 2 0 0 0 2 2h1l1-5"/></svg>',
    target: '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="4"/><circle cx="12" cy="12" r="1" fill="currentColor"/></svg>',
    users: '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M16 19v-1.5A3.5 3.5 0 0 0 12.5 14h-5A3.5 3.5 0 0 0 4 17.5V19"/><circle cx="10" cy="8" r="3.2"/><path d="M20 19v-1.4a3.5 3.5 0 0 0-2.6-3.3"/><path d="M15.5 5.2a3.2 3.2 0 0 1 0 5.6"/></svg>',
  };

  function kpiCard({ icon, iconClass, label, value, sub, deltaHtml = '', spark = '' }) {
    return `<div class="kpi">
      <div class="kpi-top">
        <span class="kpi-icon ${iconClass || ''}">${icon}</span>
        <span class="kpi-label">${label}</span>
        ${deltaHtml}
      </div>
      <div class="kpi-value">${value}</div>
      <div class="kpi-sub">${sub}</div>
      ${spark ? `<div class="kpi-spark">${spark}</div>` : ''}
    </div>`;
  }

  function renderHeader(d) {
    const health = d.health || {};
    const pill = $('#health-pill');
    const text = { ok: 'Всё в норме', warn: 'Требует внимания', crit: 'Есть проблемы' }[health.status] || 'Нет данных';
    pill.className = `health-pill ${health.status || 'loading'}`;
    pill.title = health.summary || '';
    $('#health-text').textContent = text;
    $('#updated-at').textContent = clockTime(d.generated_at, true);
    $('#updated-at').title = new Date(d.generated_at * 1000).toLocaleString('ru-RU');
    $$('#period-switch button').forEach((b) => b.classList.toggle('active', Number(b.dataset.days) === state.days));
    const intervals = {};
    (d.collectors || []).forEach((c) => { intervals[c.name] = c.interval; });
    $('#footer-info').textContent =
      `домены — каждые ${fmtInterval(intervals.domains)} · Директ и Метрика — каждые ${fmtInterval(intervals.direct || 300)}` +
      (state.mode === 'static' ? ' · статическая версия' : '');
    $$('.period-label').forEach((el) => { el.textContent = periodText(state.days); });
  }

  function renderKpis(d) {
    const h = d.health || {};
    const direct = d.direct.totals || {};
    const prevDirect = d.direct.prev || {};
    const met = d.metrika.totals || {};
    const prevMet = d.metrika.prev || {};
    const checks = d.domains.length ? d.domains.reduce((acc, x) => acc + (x.uptime_24h == null ? 0 : x.uptime_24h), 0) / d.domains.filter((x) => x.uptime_24h != null).length : null;
    const mainHost = d.domains[0] || {};
    const domainSpark = sparkSvg((mainHost.spark || []).map((s) => s.ms), '#34d399');

    const sources = d.metrika.sources || [];
    const leadParts = d.metrika.channels
      .filter((c) => c.leads > 0)
      .slice(0, 2)
      .map((c) => `${esc(c.label)} — ${fmtInt(c.leads)}`)
      .join(' · ');
    const leads = met.leads != null ? met.leads : 0;

    const kpiDomain = kpiCard({
      icon: KPI_ICONS.shield, iconClass: 'green',
      label: 'Домены онлайн',
      value: `${fmtInt(h.domains_online)} <small>/ ${fmtInt(h.domains_total)}</small>`,
      sub: `${h.tls_min_days != null ? `мин. TLS ${h.tls_min_days} дн.` : 'TLS —'} · аптайм 24 ч ${checks != null ? fmtPct(checks, 1) : '—'}`,
      deltaHtml: h.failing && h.failing.length ? `<span class="kpi-delta down">↓ ${h.failing.length} ${plural(h.failing.length, 'сбой', 'сбоя', 'сбоев')}</span>` : '',
      spark: domainSpark,
    });

    const kpiDirect = kpiCard({
      icon: KPI_ICONS.megaphone, iconClass: 'blue',
      label: `Расход в Директе · ${dayWord(state.days)}`,
      value: fmtMoney(direct.cost),
      sub: `${fmtInt(direct.clicks)} кликов · ${fmtInt(direct.impressions)} показов · CTR ${fmtPct(direct.ctr)}`,
      deltaHtml: deltaChip(direct.cost, prevDirect.cost, { neutral: true }),
      spark: sparkSvg((d.direct.daily || []).map((x) => x.cost), '#60a5fa'),
    });

    const kpiLeads = kpiCard({
      icon: KPI_ICONS.target, iconClass: 'violet',
      label: `Заявки из Метрики · ${dayWord(state.days)}`,
      value: fmtInt(leads),
      sub: `старт формы ${fmtInt(met.goals && met.goals.form_start)} → отправка ${fmtInt(met.goals && met.goals.form_submit)}` +
        (leadParts ? ` · ${leadParts}` : ''),
      deltaHtml: deltaChip(leads, prevMet.leads),
    });

    const kpiTraffic = kpiCard({
      icon: KPI_ICONS.users, iconClass: 'cyan',
      label: `Трафик · ${dayWord(state.days)}`,
      value: fmtInt(met.visits),
      sub: `${fmtInt(met.users)} пользователей · отказы ${fmtPct(met.bounce_rate, 1)} · глубина ${fmtNum(met.page_depth, 2)}`,
      deltaHtml: deltaChip(met.visits, prevMet.visits),
      spark: sparkSvg(dailyVisits(d), '#22d3ee'),
    });

    $('#kpis').innerHTML = kpiDomain + kpiDirect + kpiLeads + kpiTraffic;
  }

  function dailyVisits(d) {
    const map = {};
    (d.direct.daily || []).forEach((x) => { map[x.date] = 0; });
    (d.metrika.daily_channels || []).forEach((x) => { map[x.date] = (map[x.date] || 0) + x.visits; });
    return Object.keys(map).sort().map((k) => map[k]);
  }

  /* ------------------------------------------------------------------ domains */

  function renderDomains(d) {
    const h = d.health || {};
    const first = d.collectors.find((c) => c.name === 'domains');
    $('#domains-hint').innerHTML =
      `<b>${h.domains_online} из ${h.domains_total}</b> доступны · проверка каждые ${fmtInterval(first ? first.interval : 60)} · аптайм за 24 ч и 7 дн.`;

    const html = d.domains.map((x) => {
      const cls = x.ok === true ? 'ok' : x.ok === false ? 'bad' : 'unknown';
      const labelText = x.host === d.meta.domain ? 'Основной домен'
        : x.host.startsWith('www.') ? 'Редирект на основной'
        : x.label;
      let redirect = '';
      if (x.error) {
        redirect = `<div class="domain-redirect" style="color:var(--red)">${esc(x.error)}</div>`;
      } else if (x.final_url && x.final_url !== `https://${x.host}/`) {
        try {
          const u = new URL(x.final_url);
          if (u.host !== x.host) redirect = `<div class="domain-redirect">→ ${esc(u.host)}${u.pathname !== '/' ? esc(u.pathname) : ''}</div>`;
        } catch (_) { /* ignore */ }
      }

      const tls = x.tls_days == null ? '<span>—</span>'
        : `<span class="${x.tls_days < 7 ? 'tls-bad' : x.tls_days < 14 ? 'tls-warn' : ''}">TLS ${x.tls_days} дн.</span>`;
      const code = x.status == null ? '<span class="pill-code unknown">—</span>'
        : `<span class="pill-code">${x.status}</span>`;

      let ticks = '';
      if (x.spark && x.spark.length) {
        ticks = x.spark.map((b) => {
          const title = `${new Date(b.t * 1000).toLocaleString('ru-RU', { hour: '2-digit', minute: '2-digit' })} · ${b.ok ? 'OK' : 'ошибка'}${b.ms != null ? ' · ' + fmtMs(b.ms) : ''}`;
          return `<span class="tick ${b.ok ? '' : 'bad'}" title="${esc(title)}"></span>`;
        }).join('');
      } else {
        ticks = Array.from({ length: 48 }, () => '<span class="tick empty"></span>').join('');
      }

      return `<div class="domain ${cls}" title="${esc(x.host)}${x.error ? ' — ' + esc(x.error) : ''}">
        <div class="domain-top">
          <span class="dot"></span>
          <span class="domain-host">${esc(x.host)}</span>
          <span class="domain-tag">${esc(groupLabel(x.group))}</span>
        </div>
        <div class="domain-label">${esc(labelText)}</div>
        <div class="domain-meta">${code}<span>${fmtMs(x.latency_ms)}</span>${tls}</div>
        ${redirect}
        <div class="domain-spark">${ticks}</div>
        <div class="domain-foot"><span>24 ч: <b>${x.uptime_24h != null ? fmtPct(x.uptime_24h, 1) : '—'}</b></span><span>7 дн: <b>${x.uptime_7d != null ? fmtPct(x.uptime_7d, 1) : '—'}</b></span></div>
      </div>`;
    }).join('');

    $('#domain-grid').innerHTML = html;
  }

  /* ------------------------------------------------------------------ direct */

  const DIRECT_NUM_COLS = [
    { key: 'impressions', label: 'Показы' },
    { key: 'clicks', label: 'Клики' },
    { key: 'ctr', label: 'CTR' },
    { key: 'cost', label: 'Расход' },
    { key: 'avg_cpc', label: 'CPC' },
    { key: 'conversions', label: 'Конв.' },
    { key: 'cpa', label: 'CPL' },
  ];

  const DIRECT_FORMAT = {
    impressions: (v) => fmtInt(v),
    clicks: (v) => fmtInt(v),
    ctr: (v) => fmtPct(v),
    cost: (v) => fmtMoney(v),
    avg_cpc: (v) => fmtMoney(v),
    conversions: (v) => fmtNum(v, 1),
    cpa: (v) => fmtMoney(v),
  };

  function renderDirect(d) {
    const direct = d.direct;
    const t = direct.totals;
    const prev = direct.prev;

    // Шапка
    const headRight = [];
    headRight.push(`<span class="badge ${direct.active_campaigns ? 'b-green' : 'b-amber'}">включено ${direct.active_campaigns} из ${direct.total_campaigns}</span>`);
    const crits = direct.warnings.filter((w) => w.level === 'crit');
    const warns = direct.warnings.filter((w) => w.level === 'warn');
    if (crits.length) headRight.push(`<span class="badge b-red" title="${esc(crits.map((w) => w.text).join('; '))}">отклонения: ${crits.length}</span>`);
    if (warns.length) headRight.push(`<span class="badge b-amber" title="${esc(warns.map((w) => w.text).join('; '))}">предупреждений: ${warns.length}</span>`);
    $('#direct-head-right').innerHTML = headRight.join('');
    $('#direct-sub').textContent = `Кампании, объявления, статусы модерации и сравнение · ${periodText(state.days)}`;

    // Метрики
    const stats = [
      { label: 'Показы', value: fmtInt(t.impressions) },
      { label: 'Клики', value: fmtInt(t.clicks), cls: 'accent-blue' },
      { label: 'CTR', value: fmtPct(t.ctr) },
      { label: 'Расход', value: fmtMoney(t.cost), cls: 'accent-amber' },
      { label: 'Ср. клик', value: fmtMoney(t.avg_cpc) },
      { label: 'Конверсии', value: fmtNum(t.conversions, 1), cls: 'accent-green' },
      { label: 'CPL', value: fmtMoney(t.cpa), cls: 'accent-violet' },
    ];
    $('#direct-stats').innerHTML = stats.map((s) =>
      `<div class="stat"><div class="stat-label">${s.label}</div><div class="stat-value ${s.cls || ''}">${s.value}</div></div>`
    ).join('');

    // Кампании
    const camps = [...direct.campaigns].sort((a, b) => {
      const ao = a.state === 'ON' ? 1 : 0;
      const bo = b.state === 'ON' ? 1 : 0;
      if (ao !== bo) return bo - ao;
      if (b.stats.impressions !== a.stats.impressions) return b.stats.impressions - a.stats.impressions;
      return b.id - a.id;
    });
    $('#camps-note').textContent = `${direct.active_campaigns} вкл · ${direct.total_campaigns} всего`;
    $('#camp-list').innerHTML = camps.map((c) => {
      const notes = [];
      if (c.status === 'REJECTED') notes.push(`<div class="camp-note crit">${esc(c.clarification || 'Отклонена модерацией')}</div>`);
      if (c.state === 'ON' && c.ads_active === 0) notes.push('<div class="camp-note">Включена, но активных объявлений нет</div>');
      return `<div class="camp ${c.state === 'ON' ? 'on' : 'off'}">
        <div class="camp-top">${statusBadge(c.status)}${stateBadge(c.state)}<span class="camp-chip">${esc(c.short_name || shortCampaign(c.name))}</span></div>
        <div class="camp-name" title="${esc(c.name)}">${esc(c.name)}</div>
        <div class="camp-meta">
          <span>показы <b>${fmtInt(c.stats.impressions)}</b></span>
          <span>клики <b>${fmtInt(c.stats.clicks)}</b></span>
          <span>расход <b>${fmtMoney(c.stats.cost)}</b></span>
          <span title="Активных (или показывающих) объявлений / всего в кампании">объявлений <b>${c.ads_active}/${c.ads_total}</b></span>
        </div>
        ${notes.join('')}
      </div>`;
    }).join('') || '<div class="empty">Кампаний не найдено</div>';

    renderDirectTable(d);
    renderDirectChart(d);
  }

  function directColumns(mode) {
    if (mode === 'ads') {
      return [{ key: 'name', label: 'Объявление', sortKey: 'name', always: true }, { key: 'status', label: 'Статус', sortKey: 'status' }, ...DIRECT_NUM_COLS];
    }
    return [{ key: 'name', label: 'Кампания', sortKey: 'name', always: true }, { key: 'status', label: 'Статус', sortKey: 'status' }, ...DIRECT_NUM_COLS];
  }

  function filterOptions() {
    return [
      { key: 'all', label: 'Все' },
      { key: 'active', label: 'Не в архиве' },
      { key: 'shown', label: 'С показами' },
    ];
  }

  function isActiveRow(r) {
    return r.state !== 'ARCHIVED' && r.state !== 'REPORT_OLD';
  }

  function directRows(d, mode) {
    const direct = d.direct;
    if (mode === 'ads') {
      return direct.ads.map((a) => {
        const inApi = a.in_api !== false;
        return {
          id: a.id,
          inApi,
          kind: a.kind || null,
          name: inApi ? (a.title || 'Без заголовка') : (a.title || 'Нейрообъявление'),
          sub: inApi
            ? (a.text || '')
            : (a.text || `ID ${a.id} · есть в отчёте Директа, но отсутствует в списке объявлений API`),
          campaign: a.campaign_name || '',
          campaignShort: shortCampaign(a.campaign_name),
          status: a.status,
          state: a.state,
          clarification: a.clarification,
          ...a.stats,
        };
      });
    }
    return direct.campaigns.map((c) => ({
      id: c.id,
      inApi: true,
      name: c.name,
      short: shortCampaign(c.name),
      startDate: c.start_date,
      adsActive: c.ads_active,
      adsTotal: c.ads_total,
      status: c.status,
      state: c.state,
      clarification: c.clarification,
      ...c.stats,
    }));
  }

  function renderDirectTable(d) {
    const mode = state.tableMode;
    const cols = directColumns(mode);
    const sort = state.sort[mode];
    const rows = directRows(d, mode);

    // Чипы фильтра (с количеством записей)
    const opts = filterOptions();
    const counts = {
      all: rows.length,
      active: rows.filter(isActiveRow).length,
      shown: rows.filter((r) => (r.impressions || 0) > 0).length,
    };
    $('#table-filter').innerHTML = opts.map((o) =>
      `<button type="button" class="chip ${state.filter === o.key ? 'active' : ''}" data-filter="${o.key}">${o.label}<span class="chip-count">${counts[o.key]}</span></button>`
    ).join('');
    $('#table-search').placeholder = mode === 'ads' ? 'Поиск по объявлению…' : 'Поиск по кампании…';

    let filtered = rows.filter((r) => {
      if (state.filter === 'active') return isActiveRow(r);
      if (state.filter === 'shown') return (r.impressions || 0) > 0;
      return true;
    });
    if (state.search) {
      const q = state.search.toLowerCase();
      filtered = filtered.filter((r) =>
        `${r.name} ${r.sub || ''} ${r.campaign || ''} ${r.short || ''} ${r.id || ''}`.toLowerCase().includes(q)
      );
    }

    filtered.sort((a, b) => {
      let va, vb;
      if (sort.key === 'name') { va = a.name || ''; vb = b.name || ''; }
      else if (sort.key === 'status') { va = `${a.status || ''} ${a.state || ''}`; vb = `${b.status || ''} ${b.state || ''}`; }
      else { va = a[sort.key]; vb = b[sort.key]; }
      if (typeof va === 'string' || typeof vb === 'string') {
        const c = String(va || '').localeCompare(String(vb || ''), 'ru');
        return sort.dir === 'asc' ? c : -c;
      }
      const na = va == null ? -Infinity : Number(va);
      const nb = vb == null ? -Infinity : Number(vb);
      if (na === nb) return (b.id || 0) - (a.id || 0);
      return sort.dir === 'asc' ? na - nb : nb - na;
    });

    $('#compare-head').innerHTML = '<tr>' + cols.map((col) => {
      const sortKey = col.sortKey || col.key;
      const active = sort.key === sortKey;
      const arrow = active ? `<span class="sort-arrow">${sort.dir === 'asc' ? '▲' : '▼'}</span>` : '';
      const cls = [col.key !== 'name' && col.key !== 'status' ? 'num' : '', 'sortable', active ? 'sorted' : ''].filter(Boolean).join(' ');
      return `<th class="${cls}" data-key="${sortKey}">${col.label}${arrow}</th>`;
    }).join('') + '</tr>';

    const body = filtered.map((r) => {
      const dim = mode === 'ads' ? !isActiveRow(r) : r.state !== 'ON';
      let mainCell;
      if (mode === 'ads') {
        mainCell = `<div class="cell-main">
          <div class="cell-title">${esc(r.name)}</div>
          <div class="cell-tags">${r.kind === 'neuro' ? '<span class="camp-chip neuro">нейро</span>' : ''}<span class="camp-chip" title="${esc(r.campaign)}">${esc(r.campaignShort)}</span></div>
          ${r.sub ? `<div class="cell-sub" title="${esc(r.sub)}">${esc(r.sub)}</div>` : ''}
        </div>`;
      } else {
        mainCell = `<div class="cell-main">
          <div class="cell-title">${esc(r.short)}</div>
          <div class="cell-tags">
            <span class="camp-chip">старт ${esc(r.startDate || '—')}</span>
            <span class="camp-chip">объявлений ${r.adsActive}/${r.adsTotal}</span>
            ${r.state === 'ON' && r.adsActive === 0 ? '<span class="camp-chip" style="background:var(--amber-soft);color:#fcd98a">нет активных объявлений</span>' : ''}
          </div>
          <div class="cell-sub" title="${esc(r.name)}">${esc(r.name)}</div>
        </div>`;
      }
      const statusCell = r.inApi === false
        ? `<div class="cell-tags" style="margin-top:0">${stateBadge(r.state)}</div>`
        : `<div class="cell-tags" style="margin-top:0">${statusBadge(r.status)}${stateBadge(r.state)}</div>`;
      const numCells = DIRECT_NUM_COLS.map((col) => {
        const v = r[col.key];
        const text = DIRECT_FORMAT[col.key](v);
        const zero = v == null || Number(v) === 0;
        return `<td class="num ${zero ? 'zero' : ''}">${text}</td>`;
      }).join('');
      return `<tr class="${dim ? 'row-dim' : ''}">${`<td>${mainCell}</td>`}${`<td>${statusCell}</td>`}${numCells}</tr>`;
    }).join('');

    $('#compare-body').innerHTML = body;
    $('#compare-empty').classList.toggle('hidden', filtered.length > 0);
  }

  /* ------------------------------------------------------------------ charts */

  function ensureChart(key, elId) {
    const el = document.getElementById(elId);
    if (!el || typeof echarts === 'undefined') return null;
    if (!charts[key]) charts[key] = echarts.init(el, null, { renderer: 'canvas' });
    return charts[key];
  }

  function baseAxisStyle() {
    return {
      axisLine: { lineStyle: { color: 'rgba(148,163,184,.16)' } },
      axisTick: { show: false },
      axisLabel: { color: '#738096', fontSize: 10.5, fontFamily: 'Manrope, sans-serif' },
      splitLine: { lineStyle: { color: 'rgba(148,163,184,.07)' } },
    };
  }
  function baseTooltip() {
    return {
      backgroundColor: 'rgba(13,21,36,.96)',
      borderColor: 'rgba(148,163,184,.22)',
      borderWidth: 1,
      padding: [8, 11],
      textStyle: { color: '#eef2f9', fontSize: 12, fontFamily: 'Manrope, sans-serif' },
      extraCssText: 'border-radius:10px;box-shadow:0 12px 32px rgba(0,0,0,.45);',
    };
  }
  function toggleChartEmpty(elId, show, text) {
    const el = document.getElementById(elId);
    if (!el) return;
    const parent = el.parentElement;
    let empty = parent.querySelector('.chart-empty');
    if (show) {
      if (!empty) {
        empty = document.createElement('div');
        empty.className = 'chart-empty';
        parent.appendChild(empty);
      }
      empty.textContent = text;
      empty.classList.remove('hidden');
    } else if (empty) {
      empty.classList.add('hidden');
    }
  }

  function renderDirectChart(d) {
    const chart = ensureChart('direct', 'chart-direct');
    if (!chart) return;
    const daily = d.direct.daily || [];
    const labels = daily.map((x) => shortDate(x.date));
    const impressions = daily.map((x) => x.impressions);
    const clicks = daily.map((x) => x.clicks);
    const maxLabels = 9;
    const step = Math.max(0, Math.ceil(labels.length / maxLabels) - 1);
    chart.setOption({
      animationDuration: 350,
      textStyle: { fontFamily: 'Manrope, sans-serif' },
      grid: { left: 4, right: 10, top: 30, bottom: 2, containLabel: true },
      legend: {
        top: 0, right: 0, icon: 'roundRect', itemWidth: 9, itemHeight: 9, itemGap: 14,
        textStyle: { color: '#8b98ad', fontSize: 11 },
        data: ['Показы', 'Клики'],
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow', shadowStyle: { color: 'rgba(148,163,184,.06)' } },
        ...baseTooltip(),
      },
      xAxis: {
        type: 'category', data: labels, boundaryGap: true,
        ...baseAxisStyle(),
        axisLabel: { ...baseAxisStyle().axisLabel, interval: step, hideOverlap: true },
      },
      yAxis: {
        type: 'value', minInterval: 1,
        ...baseAxisStyle(),
        axisLabel: { ...baseAxisStyle().axisLabel, precision: 0 },
      },
      series: [
        {
          name: 'Показы', type: 'bar', data: impressions, barMaxWidth: 18,
          itemStyle: { color: '#60a5fa', borderRadius: [4, 4, 0, 0], opacity: 0.85 },
        },
        {
          name: 'Клики', type: 'line', data: clicks, smooth: 0.35, showSymbol: false,
          symbol: 'circle', symbolSize: 6,
          lineStyle: { color: '#34d399', width: 2 },
          itemStyle: { color: '#34d399' },
        },
      ],
    }, true);
    const totalImp = impressions.reduce((a, b) => a + (b || 0), 0);
    const totalClk = clicks.reduce((a, b) => a + (b || 0), 0);
    toggleChartEmpty('chart-direct', totalImp === 0 && totalClk === 0, 'Показов за период пока нет — данные появятся после запуска кампаний');
  }

  function renderMetrikaChart(d) {
    const chart = ensureChart('metrika', 'chart-metrika');
    if (!chart) return;
    const dates = (d.direct.daily || []).map((x) => x.date);
    const labels = dates.map((x) => shortDate(x));
    const sources = d.metrika.sources || [];
    const daily = d.metrika.daily_sources || [];

    const series = sources.map((s, i) => {
      const map = {};
      daily.forEach((row) => { if (row.dim === s.dim) map[row.date] = row.visits; });
      return {
        name: s.label,
        type: 'bar',
        stack: 'visits',
        barMaxWidth: 20,
        emphasis: { focus: 'series' },
        itemStyle: { color: PALETTE[i % PALETTE.length], borderRadius: [2, 2, 0, 0] },
        data: dates.map((date) => map[date] || 0),
      };
    });

    const maxLabels = 9;
    const step = Math.max(0, Math.ceil(labels.length / maxLabels) - 1);
    chart.setOption({
      animationDuration: 350,
      textStyle: { fontFamily: 'Manrope, sans-serif' },
      grid: { left: 4, right: 10, top: 32, bottom: 2, containLabel: true },
      legend: {
        top: 0, right: 0, icon: 'roundRect', itemWidth: 9, itemHeight: 9, itemGap: 14,
        textStyle: { color: '#8b98ad', fontSize: 11 },
        type: 'scroll',
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow', shadowStyle: { color: 'rgba(148,163,184,.06)' } },
        ...baseTooltip(),
      },
      xAxis: {
        type: 'category', data: labels,
        ...baseAxisStyle(),
        axisLabel: { ...baseAxisStyle().axisLabel, interval: step, hideOverlap: true },
      },
      yAxis: {
        type: 'value', minInterval: 1,
        ...baseAxisStyle(),
        axisLabel: { ...baseAxisStyle().axisLabel, precision: 0 },
      },
      series,
    }, true);
    const hasData = daily.some((x) => x.visits > 0);
    toggleChartEmpty('chart-metrika', !hasData, 'Нет данных по UTM-источникам за период');
  }

  /* ------------------------------------------------------------------ metrika */

  const FUNNEL_COLORS = ['#60a5fa', '#a78bfa', '#34d399', '#fbbf24'];

  function renderMetrika(d) {
    const met = d.metrika;
    const t = met.totals;
    $('#counter-tag').textContent = `счётчик ${d.meta.counter_id}`;
    $('#metrika-head-right').innerHTML =
      `<span class="badge b-blue">${fmtInt(t.visits)} визитов</span>` +
      `<span class="badge b-green">${fmtInt(t.leads)} заявок</span>` +
      `<span class="badge b-violet">CR ${fmtPct(t.conversion, 2)}</span>`;

    // Воронка
    const funnel = met.funnel || [];
    const maxCount = Math.max(1, ...funnel.map((f) => f.count || 0));
    $('#funnel').innerHTML = funnel.map((f, i) => {
      const prev = i > 0 ? funnel[i - 1].count : null;
      const conv = i > 0 && prev ? (f.count / prev) * 100 : null;
      const note = i === 0 ? 'старт' : conv != null ? `${fmtPct(conv, 0)} от пред.` : '—';
      const width = Math.max((f.count / maxCount) * 100, (f.count || 0) > 0 ? 4 : 0);
      return `<div class="funnel-row">
        <div class="funnel-head">
          <span class="funnel-title">${esc(f.title)}</span>
          <span class="funnel-count">${fmtInt(f.count)}<small>${note}</small></span>
        </div>
        <div class="funnel-bar"><div class="funnel-fill" style="width:${width}%;${width === 0 ? 'background:transparent' : ''}"></div></div>
      </div>`;
    }).join('');
    $('#funnel-note').textContent = `все каналы · ${fmtInt(t.visits)} визитов`;
    const extraGoals = met.goals_meta.filter((g) => !g.funnel);
    $('#funnel-extra').innerHTML = extraGoals.map((g) =>
      `<span>${esc(g.title)}: <b>${fmtInt(t.goals[g.key])}</b></span>`
    ).join('') + `<span>визиты без заявки: <b>${fmtInt(Math.max(0, t.visits - t.leads))}</b></span>`;

    // Карточки источников
    const sources = met.sources || [];
    $('#source-cards').innerHTML = sources.map((s, i) => {
      return `<div class="source-card ${i === 0 ? 'lead' : ''}">
        <div class="source-head">
          <span class="source-dot" style="background:${PALETTE[i % PALETTE.length]}"></span>
          <span class="source-name" title="${esc(s.label)}">${esc(s.label)}</span>
          <span class="source-share">${s.share != null ? fmtPct(s.share, 1) : '—'}</span>
        </div>
        <div class="source-big">
          <span class="source-visits">${fmtInt(s.visits)}</span>
          <span class="source-unit">визитов</span>
        </div>
        <div class="source-metrics">
          <div><div class="sm-label">Пользователи</div><div class="sm-val">${fmtInt(s.users)}</div></div>
          <div><div class="sm-label">Отказы</div><div class="sm-val">${fmtPct(s.bounce_rate, 1)}</div></div>
          <div><div class="sm-label">Глубина</div><div class="sm-val">${fmtNum(s.page_depth, 2)}</div></div>
          <div><div class="sm-label">Заявки · CR</div><div class="sm-val ${s.leads > 0 ? 'good' : ''}">${fmtInt(s.leads)} · ${fmtPct(s.conversion, 2)}</div></div>
        </div>
      </div>`;
    }).join('') || '<div class="empty">Нет данных по источникам</div>';

    renderMetrikaTable(d);
    renderMetrikaChart(d);
  }

  function renderMetrikaTable(d) {
    const met = d.metrika;
    const mode = state.metrikaMode;
    const rows = mode === 'sources' ? (met.sources || []) : (met.channels || []);
    const firstLabel = mode === 'sources' ? 'UTM-источник' : 'Канал';

    $('#metrika-mode').querySelectorAll('button').forEach((b) => b.classList.toggle('active', b.dataset.mode === mode));
    $('#metrika-table-note').textContent = mode === 'sources'
      ? `${rows.length} ${plural(rows.length, 'источник', 'источника', 'источников')} с UTM-метками`
      : `${rows.length} ${plural(rows.length, 'канал', 'канала', 'каналов')} Метрики`;

    const head = `<tr>
      <th>${firstLabel}</th>
      <th class="num">Визиты</th>
      <th class="num">Доля</th>
      <th class="num">Польз.</th>
      <th class="num">Отказы</th>
      <th class="num">Глубина</th>
      <th class="num" title="Начал заполнять форму">Старт</th>
      <th class="num" title="Отправил заявку">Заявка</th>
      <th class="num" title="Квалифицированный лид">Квалиф.</th>
      <th class="num" title="Контракт подписан">Контракт</th>
      <th class="num" title="Конверсия в заявку">CR</th>
    </tr>`;
    $('#metrika-head').innerHTML = head;

    $('#metrika-body').innerHTML = rows.map((r, i) => {
      const color = PALETTE[i % PALETTE.length];
      const g = r.goals || {};
      return `<tr>
        <td><div class="cell-tags" style="margin-top:0"><span class="source-dot" style="background:${color}"></span><span class="cell-title">${esc(r.label)}</span></div></td>
        <td class="num">${fmtInt(r.visits)}</td>
        <td class="num dim">${fmtPct(r.share, 1)}</td>
        <td class="num">${fmtInt(r.users)}</td>
        <td class="num">${fmtPct(r.bounce_rate, 1)}</td>
        <td class="num">${fmtNum(r.page_depth, 2)}</td>
        <td class="num ${!g.form_start ? 'zero' : ''}">${fmtInt(g.form_start || 0)}</td>
        <td class="num ${!r.leads ? 'zero' : ''}">${fmtInt(r.leads || 0)}</td>
        <td class="num ${!g.qualified_lead ? 'zero' : ''}">${fmtInt(g.qualified_lead || 0)}</td>
        <td class="num ${!g.contract_signed ? 'zero' : ''}">${fmtInt(g.contract_signed || 0)}</td>
        <td class="num ${!r.conversion ? 'zero' : ''}">${fmtPct(r.conversion, 2)}</td>
      </tr>`;
    }).join('');
  }

  /* ------------------------------------------------------------------ events & collectors */

  const SEVERITY_ICON = { crit: '!', warn: '!', ok: '✓', info: 'i' };

  function renderEvents(d) {
    const events = d.events || [];
    $('#events-note').textContent = `${events.length} ${plural(events.length, 'запись', 'записи', 'записей')}`;
    $('#events-list').innerHTML = events.map((e) => {
      const abs = new Date(e.ts * 1000).toLocaleString('ru-RU');
      return `<div class="event sev-${esc(e.severity)}">
        <div class="event-icon" aria-hidden="true">${SEVERITY_ICON[e.severity] || '·'}</div>
        <div class="event-body">
          <div class="event-title">${esc(e.title)}</div>
          ${e.detail ? `<div class="event-detail">${esc(e.detail)}</div>` : ''}
        </div>
        <div class="event-time" title="${esc(abs)}">${esc(eventTime(e.ts))}</div>
      </div>`;
    }).join('') || '<div class="empty">Событий пока нет</div>';
  }

  function renderCollectors(d) {
    const list = d.collectors || [];
    $('#collectors-list').innerHTML = list.map((c) => {
      const cls = c.ok === false ? 'err' : c.stale ? 'warn' : c.ok === true ? 'ok' : '';
      const sub = c.error
        ? `<span style="color:var(--red)">${esc(c.error)}</span>`
        : `каждые ${fmtInterval(c.interval)}${c.duration_ms != null ? ` · ${fmtNum(c.duration_ms / 1000, 1)} с` : ''}`;
      return `<div class="collector ${cls}">
        <span class="collector-dot"></span>
        <div class="collector-main">
          <div class="collector-name">${esc(c.label)}</div>
          <div class="collector-sub">${sub}</div>
        </div>
        <div class="collector-time" title="${c.ts ? esc(new Date(c.ts * 1000).toLocaleString('ru-RU')) : ''}">${c.ts ? esc(timeAgo(c.ts)) : 'ожидание'}</div>
      </div>`;
    }).join('');

    $('#sys-meta').innerHTML = `
      <div>Счётчик Метрики<b>${esc(d.meta.counter_id)}</b></div>
      <div>Домен<b>${esc(d.meta.domain)}</b></div>
      <div>Хранение проверок<b>${esc(d.meta.retention_days)} ${plural(d.meta.retention_days, 'день', 'дня', 'дней')}</b></div>
      <div>Режим работы<b>${state.mode === 'static' ? 'статическая копия' : 'локальный сервер'}</b></div>
    `;
  }

  /* ------------------------------------------------------------------ render all */

  function currentData() {
    if (state.mode === 'static') {
      const pkg = state.staticData && state.staticData.packages && state.staticData.packages[String(state.days)];
      return pkg || null;
    }
    return state.data;
  }

  function renderAll() {
    const d = currentData();
    if (!d) return;
    renderHeader(d);
    renderKpis(d);
    renderDomains(d);
    renderDirect(d);
    renderMetrika(d);
    renderEvents(d);
    renderCollectors(d);
    requestAnimationFrame(() => {
      if (charts.direct) charts.direct.resize();
      if (charts.metrika) charts.metrika.resize();
    });
  }

  /* ------------------------------------------------------------------ data loading */

  async function fetchLocal(days) {
    const resp = await fetch(`/api/overview?days=${days}`, { cache: 'no-store' });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const ct = resp.headers.get('content-type') || '';
    if (!ct.includes('application/json')) throw new Error('not-api');
    return resp.json();
  }

  async function loadLocal(days, silent = false) {
    if (state.loading) return;
    state.loading = true;
    try {
      const data = await fetchLocal(days);
      if (state.mode === 'local' && state.days === days) {
        state.data = data;
        renderAll();
        // Если коллекторы ещё не успели отработать — быстро перечитываем.
        const noChecks = data.domains.every((x) => x.checked_at == null);
        if (noChecks) setTimeout(() => loadLocal(state.days, true), 2500);
      }
    } catch (err) {
      if (!silent) {
        if (state.mode === null) {
          // API недоступен — пробуем статическую зашифрованную версию.
          await initStatic();
        } else {
          toast('Локальный сервер недоступен', true);
        }
      }
    } finally {
      state.loading = false;
    }
  }

  async function refresh() {
    const btn = $('#refresh-btn');
    if (btn.classList.contains('spinning')) return;
    btn.classList.add('spinning');
    btn.disabled = true;
    try {
      if (state.mode === 'static') {
        await reloadStatic();
        toast('Данные перечитаны');
      } else {
        const resp = await fetch(`/api/refresh?days=${state.days}`, { method: 'POST' });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        state.data = await resp.json();
        renderAll();
        toast('Все данные обновлены');
      }
    } catch (err) {
      toast(`Не удалось обновить: ${err.message}`, true);
    } finally {
      btn.classList.remove('spinning');
      btn.disabled = false;
    }
  }

  /* ------------------------------------------------------------------ static encrypted mode */

  function b64ToBuffer(b64) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
    return bytes;
  }

  async function decryptPayload(payload, password) {
    if (!window.crypto || !window.crypto.subtle) throw new Error('WebCrypto недоступен');
    const enc = new TextEncoder();
    const baseKey = await crypto.subtle.importKey('raw', enc.encode(password), 'PBKDF2', false, ['deriveKey']);
    const key = await crypto.subtle.deriveKey(
      { name: 'PBKDF2', salt: b64ToBuffer(payload.salt), iterations: payload.iter, hash: 'SHA-256' },
      baseKey,
      { name: 'AES-GCM', length: 256 },
      false,
      ['decrypt']
    );
    const plain = await crypto.subtle.decrypt(
      { name: 'AES-GCM', iv: b64ToBuffer(payload.iv) },
      key,
      b64ToBuffer(payload.ct)
    );
    return JSON.parse(new TextDecoder().decode(plain));
  }

  async function fetchStaticPayload() {
    // ts сбрасывает кеш GitHub Pages CDN, чтобы всегда брать свежий слепок.
    const resp = await fetch(`data/overview.json.enc?ts=${Date.now()}`, { cache: 'no-store' });
    if (!resp.ok) throw new Error('Файл данных не найден');
    return resp.json();
  }

  let staticTimer = null;
  function startStaticAutoRefresh() {
    if (staticTimer) return;
    staticTimer = setInterval(async () => {
      if (!state.password || document.hidden) return;
      try {
        const payload = await fetchStaticPayload();
        const data = await decryptPayload(payload, state.password);
        if (data && data.packages && (!state.staticData || data.generated_at !== state.staticData.generated_at)) {
          state.staticData = data;
          renderAll();
        }
      } catch (_) { /* сеть недоступна — попробуем в следующий раз */ }
    }, 45000);
  }

  async function unlockWithPassword(password, remember) {
    const payload = await fetchStaticPayload();
    const data = await decryptPayload(payload, password);
    if (!data || !data.packages) throw new Error('Повреждённый формат данных');
    state.staticData = data;
    state.password = password;
    state.mode = 'static';
    if (remember) localStorage.setItem('pulse_pw', password);
    else sessionStorage.setItem('pulse_pw', password);
    $('#lock').classList.add('hidden');
    $('#app').classList.remove('hidden');
    renderAll();
    startStaticAutoRefresh();
  }

  async function reloadStatic() {
    if (!state.password) return;
    const payload = await fetchStaticPayload();
    state.staticData = await decryptPayload(payload, state.password);
    renderAll();
  }

  function showLock() {
    $('#app').classList.add('hidden');
    $('#lock').classList.remove('hidden');
    $('#lock-password').value = '';
    $('#lock-error').textContent = '';
    setTimeout(() => $('#lock-password').focus(), 50);
  }

  async function initStatic() {
    state.mode = 'static';
    const saved = localStorage.getItem('pulse_pw') || sessionStorage.getItem('pulse_pw');
    if (saved) {
      try {
        const payload = await fetchStaticPayload();
        const data = await decryptPayload(payload, saved);
        if (data && data.packages) {
          state.staticData = data;
          state.password = saved;
          $('#lock').classList.add('hidden');
          $('#app').classList.remove('hidden');
          renderAll();
          startStaticAutoRefresh();
          return;
        }
      } catch (_) {
        localStorage.removeItem('pulse_pw');
        sessionStorage.removeItem('pulse_pw');
      }
    }
    showLock();
  }

  /* ------------------------------------------------------------------ events binding */

  function bindEvents() {
    // Период
    $('#period-switch').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-days]');
      if (!btn) return;
      const days = Number(btn.dataset.days);
      if (!days || days === state.days) return;
      state.days = days;
      $$('#period-switch button').forEach((b) => b.classList.toggle('active', Number(b.dataset.days) === days));
      if (state.mode === 'local') loadLocal(days);
      else renderAll();
    });

    $('#refresh-btn').addEventListener('click', refresh);

    // Таблица Директа: режим
    $('#table-mode').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-mode]');
      if (!btn) return;
      state.tableMode = btn.dataset.mode;
      state.filter = 'active';
      state.search = '';
      $('#table-search').value = '';
      $$('#table-mode button').forEach((b) => b.classList.toggle('active', b.dataset.mode === state.tableMode));
      const d = currentData();
      if (d) renderDirectTable(d);
    });

    // Фильтры
    $('#table-filter').addEventListener('click', (e) => {
      const btn = e.target.closest('.chip[data-filter]');
      if (!btn) return;
      state.filter = btn.dataset.filter;
      const d = currentData();
      if (d) renderDirectTable(d);
    });

    // Поиск
    $('#table-search').addEventListener('input', (e) => {
      state.search = e.target.value.trim();
      const d = currentData();
      if (d) renderDirectTable(d);
    });

    // Сортировка
    $('#compare-head').addEventListener('click', (e) => {
      const th = e.target.closest('th[data-key]');
      if (!th) return;
      const key = th.dataset.key;
      const sort = state.sort[state.tableMode];
      if (sort.key === key) sort.dir = sort.dir === 'desc' ? 'asc' : 'desc';
      else { sort.key = key; sort.dir = ['name', 'status'].includes(key) ? 'asc' : 'desc'; }
      const d = currentData();
      if (d) renderDirectTable(d);
    });

    // Таблица Метрики
    $('#metrika-mode').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-mode]');
      if (!btn) return;
      state.metrikaMode = btn.dataset.mode;
      const d = currentData();
      if (d) renderMetrikaTable(d);
    });

    // Форма входа
    $('#lock-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const input = $('#lock-password');
      const pw = input.value;
      if (!pw) return;
      const btn = $('#lock-submit');
      const err = $('#lock-error');
      err.textContent = '';
      btn.disabled = true;
      btn.textContent = 'Расшифровка…';
      try {
        await unlockWithPassword(pw, $('#lock-remember').checked);
      } catch (_) {
        err.textContent = 'Неверный пароль или повреждённый файл данных';
        input.select();
      } finally {
        btn.disabled = false;
        btn.textContent = 'Открыть дашборд';
      }
    });

    window.addEventListener('resize', () => {
      if (charts.direct) charts.direct.resize();
      if (charts.metrika) charts.metrika.resize();
    });
  }

  /* ------------------------------------------------------------------ автообновление */

  function startAutoRefresh() {
    setInterval(() => {
      if (state.mode === 'local' && !document.hidden) loadLocal(state.days, true);
    }, 20000);
  }

  /* ------------------------------------------------------------------ start */

  async function start() {
    bindEvents();
    // Сначала пробуем локальный API.
    try {
      const data = await fetchLocal(state.days);
      state.mode = 'local';
      state.data = data;
      renderAll();
      const noChecks = data.domains.every((x) => x.checked_at == null);
      if (noChecks) setTimeout(() => loadLocal(state.days, true), 2500);
      startAutoRefresh();
    } catch (_) {
      await initStatic();
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
