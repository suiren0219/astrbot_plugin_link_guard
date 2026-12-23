(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const root = document.documentElement;

  const PAGES = ['overview', 'events', 'personal', 'global', 'settings', 'guide'];
  const THEME_KEY = 'link-guard-quota-theme';
  const PAGE_COPY = {
    overview: {
      eyebrow: 'USAGE CONTROL ROOM',
      title: '额度与重置',
      description: '个人估算留在私聊，公开重置事件带证据进入订阅会话。',
    },
    events: {
      eyebrow: 'PUBLIC RESET EVIDENCE',
      title: '公开事件',
      description: '公告、可兑换重置和规则变化都在这里；全体提醒只取完成报告。',
    },
    personal: {
      eyebrow: 'PRIVATE ESTIMATES',
      title: '个人额度',
      description: '面板不读取、不展示个人估算；请在私聊里自行填写和查看。',
    },
    global: {
      eyebrow: 'SELECTIVE BROADCAST',
      title: '全局订阅',
      description: '只为当前会话订阅范围明确、已完成报告的全体临时重置。',
    },
    guide: {
      eyebrow: 'AGY RESETS',
      title: 'MCP 使用教程',
      description: '公开重置可用 MCP 查询；本机用量由管理员在私聊调用插件工具。',
    },
    settings: {
      eyebrow: 'SOURCE OPERATIONS',
      title: '设置与来源',
      description: '固定公开来源、手动检查与轮询节奏；不接触个人账号。',
    },
  };
  const SOURCE_LABELS = {
    retro_codex: 'Retro · Codex',
    retro_claude: 'Retro · Claude',
    codex_resets: 'Codex Resets',
    resettoken: 'ResetToken 规则库',
    radarultra_releases: 'RadarUltra · Releases',
    agyresets_mcp: 'AGY Resets · MCP',
  };
  const PROVIDER_LABELS = {
    codex: 'Codex',
    claude: 'Claude',
    antigravity: 'Antigravity',
    other: '其他平台',
  };
  const KIND_LABELS = {
    temporary_reset: '临时重置',
    banked_reset: '可兑换重置',
    limit_change: '限额变化',
    unknown: '未分类',
  };
  const STATE_LABELS = {
    announced: '已公告',
    reported: '报告完成',
    confirmed: '已确认',
    observing: '观察信号',
  };
  const SCOPE_LABELS = { all: '全体', plan_specific: '指定套餐', unspecified: '未说明' };

  const state = {
    page: 'overview',
    version: '',
    events: [],
    globalEvents: [],
    settings: null,
    sources: [],
    globalSubscribers: 0,
    lastCheck: 0,
    sourceError: '',
    apiError: false,
    loading: true,
    saving: false,
    checking: false,
    search: '',
    eventFilter: 'all',
    theme: 'system',
    csrf: '',
    settingsDirty: false,
  };

  const pluginBridge = window.AstrBotPluginView || window.AstrBotPluginPage;

  class ApiError extends Error {
    constructor(message, status = 0) {
      super(message);
      this.name = 'ApiError';
      this.status = status;
    }
  }

  function icon(symbolId) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', `#${symbolId}`);
    svg.append(use);
    return svg;
  }

  function text(element, value) {
    if (element) element.textContent = value == null ? '' : String(value);
    return element;
  }

  function asString(value, fallback = '') {
    if (value === null || value === undefined) return fallback;
    return typeof value === 'string' ? value : String(value);
  }

  function asNumber(value, fallback = 0) {
    const number = typeof value === 'number' ? value : Number(value);
    return Number.isFinite(number) ? number : fallback;
  }

  function safeUrl(value) {
    const raw = asString(value).trim();
    if (!raw) return '';
    try {
      const url = new URL(raw);
      return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : '';
    } catch (_error) {
      return '';
    }
  }

  function formatTime(value) {
    if (!value) return '—';
    const numeric = typeof value === 'number' ? value : Date.parse(asString(value));
    if (!Number.isFinite(numeric)) return '—';
    return new Intl.DateTimeFormat('zh-CN', {
      month: 'numeric',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(new Date(numeric < 1e12 ? numeric * 1000 : numeric));
  }

  function relativeTime(value) {
    if (!value) return '尚未检查';
    const numeric = typeof value === 'number' ? value : Date.parse(asString(value));
    if (!Number.isFinite(numeric)) return '尚未检查';
    const diff = Date.now() - (numeric < 1e12 ? numeric * 1000 : numeric);
    const minutes = Math.floor(Math.abs(diff) / 60000);
    if (minutes < 1) return '刚刚';
    if (minutes < 60) return diff >= 0 ? `${minutes} 分钟前` : `${minutes} 分钟后`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return diff >= 0 ? `${hours} 小时前` : `${hours} 小时后`;
    return diff >= 0 ? `${Math.floor(hours / 24)} 天前` : `${Math.floor(hours / 24)} 天后`;
  }

  function eventDate(value) {
    if (value === null || value === undefined || value === '') return '未标注';
    const numeric = typeof value === 'number' ? value : /^\d+(\.\d+)?$/.test(asString(value)) ? Number(value) : NaN;
    try {
      const date = Number.isFinite(numeric)
        ? new Date(numeric < 1e12 ? numeric * 1000 : numeric)
        : new Date(/^\d{4}-\d{2}-\d{2}$/.test(asString(value)) ? `${asString(value)}T00:00:00Z` : asString(value));
      if (Number.isNaN(date.getTime())) return asString(value);
      return new Intl.DateTimeFormat('zh-CN', {
        year: 'numeric',
        month: 'numeric',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      }).format(date);
    } catch (_error) {
      return asString(value);
    }
  }

  function compactEventDate(value) {
    const timestamp = eventTimestamp(value);
    if (!timestamp) return '未标注';
    return new Intl.DateTimeFormat('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(new Date(timestamp));
  }

  function eventTimestamp(value) {
    if (typeof value === 'number') return value < 1e12 ? value * 1000 : value;
    const raw = asString(value).trim();
    if (!raw) return 0;
    const numeric = /^\d+(\.\d+)?$/.test(raw) ? Number(raw) : Date.parse(raw);
    if (!Number.isFinite(numeric)) return 0;
    return numeric < 1e12 ? numeric * 1000 : numeric;
  }

  function eventTimeValue(event) {
    const eventAt = asString(event?.event_at).trim();
    return eventAt && eventTimestamp(eventAt) ? eventAt : event?.last_seen;
  }

  function globalResetEvents() {
    return state.events
      .filter(
        (event) =>
          event.scope === 'all' &&
          event.kind === 'temporary_reset' &&
          ['reported', 'confirmed'].includes(event.state) &&
          Array.isArray(event.evidence) &&
          event.evidence.some((item) => item && item.evidence_kind !== 'attribution' && (item.evidence_url || item.source_url)),
      )
      .sort(
        (left, right) =>
          eventTimestamp(eventTimeValue(right)) - eventTimestamp(eventTimeValue(left)),
      );
  }

  function latestGlobalReset() {
    return state.globalEvents[0] || null;
  }

  function readableSourceCount() {
    return state.sources.filter((item) => ['ok', 'partial'].includes(item.status)).length;
  }

  function announce(message) {
    const region = $('#announcer');
    if (!region) return;
    region.textContent = '';
    window.setTimeout(() => {
      region.textContent = message;
    }, 30);
  }

  function toast(message, isError = false) {
    const region = $('#toast-region');
    if (!region) return;
    const item = document.createElement('div');
    item.className = isError ? 'toast error' : 'toast';
    item.textContent = message;
    region.append(item);
    window.setTimeout(() => item.remove(), 4600);
    announce(message);
  }

  function apiRoute(path) {
    return asString(path).replace(/^\/+/, '');
  }

  async function apiRequest(path, options = {}) {
    if (!pluginBridge) throw new ApiError('请从 AstrBot Dashboard 的插件视图打开此页面');
    try {
      if (pluginBridge.ready) await pluginBridge.ready();
      const method = options.method === 'POST' ? 'POST' : 'GET';
      const route = apiRoute(path);
      const data =
        method === 'POST'
          ? await pluginBridge.apiPost(route, options.body || {})
          : await pluginBridge.apiGet(route, options.params || {});
      if (!data || typeof data !== 'object' || Array.isArray(data)) {
        throw new ApiError('服务返回了无法识别的数据');
      }
      if (data.ok === false || data.error) {
        throw new ApiError(asString(data.error || '请求失败'));
      }
      return data;
    } catch (error) {
      if (error instanceof ApiError) throw error;
      throw new ApiError(asString(error?.message || 'Dashboard 请求失败'));
    }
  }

  function applyTheme(choice) {
    state.theme = ['system', 'light', 'dark', 'amoled'].includes(choice) ? choice : 'system';
    root.setAttribute('data-theme', state.theme);
    if (state.theme === 'system') {
      const systemDark = window.matchMedia?.('(prefers-color-scheme: dark)').matches;
      root.setAttribute('data-resolved-theme', systemDark ? 'dark' : 'light');
    } else {
      root.setAttribute('data-resolved-theme', state.theme);
    }
    $$('[data-theme-choice]').forEach((button) => {
      button.setAttribute('aria-pressed', button.dataset.themeChoice === state.theme ? 'true' : 'false');
    });
    const iconUse = $('[data-action="theme-cycle"] use');
    if (iconUse) {
      const dark = root.dataset.resolvedTheme === 'dark' || root.dataset.resolvedTheme === 'amoled';
      iconUse.setAttribute('href', dark ? '#i-sun' : '#i-moon');
    }
    try {
      localStorage.setItem(THEME_KEY, state.theme);
    } catch (_error) {
      // Local storage can be unavailable inside a sandboxed frame.
    }
  }

  function cycleTheme() {
    const choices = ['system', 'light', 'dark', 'amoled'];
    const index = choices.indexOf(state.theme);
    applyTheme(choices[(index + 1) % choices.length]);
  }

  function go(page) {
    if (!PAGES.includes(page)) page = 'overview';
    state.page = page;
    $$('.page').forEach((section) => {
      section.hidden = section.dataset.page !== page;
    });
    $$('.nav-item').forEach((button) => {
      button.setAttribute('aria-selected', button.dataset.go === page ? 'true' : 'false');
    });
    const copy = PAGE_COPY[page];
    text($('#page-eyebrow'), copy.eyebrow);
    text($('#page-title'), copy.title);
    text($('#page-description'), copy.description);
    const heading = $('#page-title');
    if (heading && copy.title) heading.append(Object.assign(document.createElement('span'), { className: 'heading-dot', textContent: '.' }));
    if (window.location.hash !== `#${page}`) {
      history.replaceState(null, '', `#${page}`);
    }
    if (page === 'settings') renderSettings();
    if (page === 'events') renderEvents();
    if (page === 'guide') renderGuideStatus();
    window.scrollTo({ top: 0, behavior: 'instant' });
  }

  function renderHero() {
    const hero = $('#status-hero');
    const latest = latestGlobalReset();
    const readable = readableSourceCount();
    const pending = state.sources.length > 0 && state.sources.every((item) => item.status === 'idle');
    const healthy = !state.sourceError && (!state.sources.length || readable > 0 || pending);
    const evidence = latest?.evidence || [];
    const provider = PROVIDER_LABELS[latest?.provider] || '公开来源';
    const eventState = STATE_LABELS[latest?.state] || '已记录';
    const eventAt = latest ? eventTimeValue(latest) : '';
    const eventAge = eventTimestamp(eventAt) ? Date.now() - eventTimestamp(eventAt) : Infinity;
    const fresh = eventAge >= 0 && eventAge <= 48 * 60 * 60 * 1000;
    const evidenceSource = asString(evidence[0]?.source, '公开追踪源').slice(0, 80);
    hero.dataset.status = healthy ? (latest ? 'ok' : 'empty') : 'error';
    const statusDot = $('#hero-status-tag .dot');
    if (statusDot) {
      statusDot.className = `dot ${healthy ? (latest ? 'dot-live' : 'dot-amber') : 'dot-red'}`;
    }
    text($('#hero-status-label'), healthy ? (latest ? (fresh ? '额度提醒' : '最近额度记录') : '暂无新提醒') : '来源暂时不可用');
    text($('#hero-source-tag'), healthy && latest ? provider : latest ? '缓存记录' : '公开证据');
    text(
      $('#hero-title'),
      healthy
        ? latest
          ? fresh
            ? `${provider} 全体额度重置提醒`
            : `${provider} 最近一次全体重置`
          : '暂无全体额度重置提醒'
        : '额度来源暂时不可用',
    );
    text(
      $('#hero-description'),
      healthy
        ? latest
          ? fresh
            ? `公开报告：${eventDate(eventAt)} · ${eventState}。实际账户额度仍以服务商为准。`
            : `最近报告：${eventDate(eventAt)} · ${eventState}；当前没有更新的全体重置完成报告。`
          : '当前没有范围明确、带证据的全体重置完成报告。'
        : '暂时无法读取新的公开记录；已缓存的事件仍可在下方查看。',
    );
    text(
      $('#hero-version'),
      healthy && latest
        ? `证据记录 ${evidence.length} 条 · ${evidenceSource}（不代表独立确认）`
        : state.version ? `插件 v${state.version}` : '版本未加载',
    );
    text($('#hero-last-check'), latest ? eventDate(eventAt) : '—');
    text($('#hero-source-health'), latest ? `${evidence.length} 条` : '0 条');
    text($('#hero-subscribers'), `${state.globalSubscribers} 个`);
  }

  function renderStats() {
    text($('#count-global-events'), String(state.globalEvents.length));
    text($('#count-events'), String(state.events.length));
    text($('#count-sources'), `${readableSourceCount()}/${state.sources.length}`);
    text($('#runtime-interval'), `${asNumber(state.settings?.poll_interval, 900)} 秒`);
    text($('#runtime-version'), state.version ? `v${state.version}` : '—');
    text($('#runtime-last-check'), relativeTime(state.lastCheck));
  }

  function renderSources(container) {
    if (!container) return;
    container.replaceChildren();
    if (!state.sources.length) {
      const empty = document.createElement('p');
      empty.className = 'empty';
      empty.textContent = '尚未读取来源状态。';
      container.append(empty);
      return;
    }
    state.sources.forEach((source) => {
      const row = document.createElement('div');
      row.className = 'source-row';
      const dot = document.createElement('span');
      dot.className =
        source.status === 'ok'
          ? 'dot dot-live'
          : source.status === 'partial'
            ? 'dot dot-amber'
            : 'dot dot-muted';
      const name = document.createElement('span');
      name.className = 'name';
      name.textContent = SOURCE_LABELS[source.name] || source.name;
      const status = document.createElement('span');
      status.className = 'mono';
      const labels = { ok: 'ok', partial: '部分', idle: '未检查', http_error: 'http' };
      status.textContent = labels[source.status] || '不可用';
      row.append(dot, name, status);
      container.append(row);
    });
  }

  function evidenceLink(item) {
    const href = safeUrl(item.evidence_url || item.source_url);
    const wrapper = document.createElement('span');
    wrapper.className = 'evidence-link';
    const label = document.createElement('span');
    label.textContent = `${item.source || '来源'} · ${item.label || '记录'}`;
    wrapper.append(icon('i-external'), label);
    if (!href) return wrapper;
    const anchor = document.createElement('a');
    anchor.className = 'evidence-link';
    anchor.href = href;
    anchor.target = '_blank';
    anchor.rel = 'noopener noreferrer';
    anchor.append(icon('i-external'), label);
    return anchor;
  }

  function renderEvent(event, compact = false) {
    const wrapper = document.createElement('article');
    wrapper.className = compact ? 'recent-item' : 'event-row';
    const date = document.createElement('div');
    date.className = compact ? 'recent-date' : 'tag';
    date.textContent = compact ? compactEventDate(eventTimeValue(event)) : eventDate(eventTimeValue(event));
    const main = document.createElement('div');
    main.className = compact ? 'recent-copy' : 'event-main';
    const title = document.createElement('div');
    title.className = 'event-title';
    const strong = document.createElement('strong');
    strong.textContent = asString(event.title || '未命名重置事件');
    const provider = document.createElement('span');
    provider.className = 'tag';
    provider.textContent = PROVIDER_LABELS[event.provider] || '其他平台';
    title.append(strong, provider);
    const summary = document.createElement('p');
    summary.className = compact ? '' : 'event-summary';
    summary.textContent = asString(event.summary || '没有附加说明。');
    main.append(title, summary);
    const meta = document.createElement('div');
    meta.className = 'event-meta';
    const kind = document.createElement('span');
    kind.className = 'tag';
    kind.textContent = KIND_LABELS[event.kind] || '未分类';
    const scope = document.createElement('span');
    scope.className = event.scope === 'all' ? 'tag tag-green' : 'tag';
    scope.textContent = SCOPE_LABELS[event.scope] || '未说明';
    const eventState = document.createElement('span');
    eventState.className =
      event.state === 'confirmed'
        ? 'tag tag-green'
        : event.state === 'observing'
          ? 'tag tag-amber'
          : 'tag';
    eventState.textContent = STATE_LABELS[event.state] || '已记录';
    meta.append(kind, scope, eventState);
    main.append(meta);
    const evidence = Array.isArray(event.evidence) ? event.evidence.filter((item) => item && typeof item === 'object') : [];
    if (evidence.length) {
      const evidenceRow = document.createElement('div');
      evidenceRow.className = 'event-evidence';
      evidence.slice(0, compact ? 1 : 3).forEach((item) => evidenceRow.append(evidenceLink(item)));
      if (!compact && evidence.length > 3) {
        const more = document.createElement('span');
        more.className = 'field-hint';
        more.textContent = `另有 ${evidence.length - 3} 条证据`;
        evidenceRow.append(more);
      }
      main.append(evidenceRow);
    }
    wrapper.append(date, main);
    if (compact) {
      const actions = document.createElement('div');
      actions.className = 'recent-actions';
      actions.append(icon('i-arrow'));
      wrapper.append(actions);
    }
    return wrapper;
  }

  function renderRecent() {
    const container = $('#recent-events');
    container.replaceChildren();
    const globalEvents = state.globalEvents;
    if (!globalEvents.length) {
      const empty = document.createElement('p');
      empty.className = 'recent-empty';
      empty.textContent = '目前没有经过筛选的全体重置完成记录。这里不会用套餐限定的重置凑数。';
      container.append(empty);
      return;
    }
    globalEvents.slice(0, 5).forEach((event) => container.append(renderEvent(event, true)));
  }

  function filteredEvents() {
    const needle = state.search.trim().toLowerCase();
    return state.events.filter((event) => {
      if (state.eventFilter === 'global') {
        if (event.scope !== 'all') return false;
      } else if (state.eventFilter === 'temporary') {
        if (event.kind !== 'temporary_reset') return false;
      } else if (state.eventFilter === 'banked') {
        if (event.kind !== 'banked_reset') return false;
      }
      if (!needle) return true;
      return `${event.title || ''} ${event.summary || ''}`.toLowerCase().includes(needle);
    });
  }

  function renderEvents() {
    const container = $('#events-list');
    if (!container) return;
    container.replaceChildren();
    const events = filteredEvents();
    text($('#event-results'), `找到 ${events.length} 条记录`);
    if (!events.length) {
      const empty = document.createElement('p');
      empty.className = 'empty';
      empty.textContent = '当前条件下没有公开事件记录。';
      container.append(empty);
      return;
    }
    events.forEach((event) => container.append(renderEvent(event)));
  }

  function renderGuideStatus() {
    const badge = $('#guide-status');
    if (!badge) return;
    const source = state.sources.find((item) => item.name === 'agyresets_mcp');
    const status = state.loading ? 'loading' : state.apiError ? 'offline' : source?.status || 'idle';
    const tags = { ok: 'tag-green', partial: 'tag-amber', idle: '', loading: '' };
    const labels = { ok: '读取成功', partial: '部分数据', idle: '未检查', loading: '连接中', offline: '面板未连接' };
    badge.className = `tag ${tags[status] ?? 'tag-red'}`;
    text(badge, labels[status] || '不可用');
  }

  function renderSettings() {
    renderSources($('#settings-source-list'));
    const input = $('#poll-interval');
    if (input && state.settings && !state.settingsDirty) {
      input.value = String(asNumber(state.settings.poll_interval, 900));
    }
    const version = state.version ? `v${state.version}` : '—';
    text($('#settings-version'), `${version} · ${state.settings ? `${asNumber(state.settings.poll_interval, 900)}S POLL` : '未加载'}`);
    updateActions();
  }

  function updateActions() {
    const blocked = state.checking || state.saving || !state.csrf;
    for (const button of [$('#page-check'), $('#check-now')]) {
      if (button) button.disabled = blocked;
    }
    const saveButton = $('#save-settings');
    if (saveButton) saveButton.disabled = blocked || !state.settingsDirty;
  }

  function setBusy(busy) {
    ['#status-hero', '#recent-events', '#events-list', '#source-list', '#settings-source-list'].forEach(
      (selector) => $(selector)?.setAttribute('aria-busy', busy ? 'true' : 'false'),
    );
  }

  function renderAll() {
    renderHero();
    renderStats();
    renderRecent();
    if (state.page === 'events') renderEvents();
    renderSources($('#source-list'));
    renderGuideStatus();
    if (state.page === 'settings') renderSettings();
    updateActions();
    setBusy(false);
  }

  let statusRequest = null;

  function loadStatus(quiet = false) {
    if (state.checking || state.saving) return;
    if (!statusRequest) {
      statusRequest = readStatus(quiet).finally(() => { statusRequest = null; });
    }
    return statusRequest;
  }

  async function readStatus(quiet) {
    if (!quiet) {
      state.loading = true;
      setBusy(true);
      renderGuideStatus();
    }
    try {
      const data = await apiRequest('quota/status');
      state.apiError = false;
      state.version = asString(data.version);
      state.events = Array.isArray(data.events) ? data.events : [];
      state.globalEvents = globalResetEvents();
      state.settings = data.settings && typeof data.settings === 'object' ? data.settings : { poll_interval: 900 };
      state.sources = Array.isArray(data.sources) ? data.sources : [];
      state.globalSubscribers = asNumber(data.global_subscribers, 0);
      state.lastCheck = asNumber(data.last_check, 0);
      state.sourceError = asString(data.source_error);
      state.csrf = asString(data.csrf);
      state.loading = false;
      $('#boot-screen').hidden = true;
      $('#app-shell').hidden = false;
      text($('#connection-text'), '已连接');
      $('#connection-indicator')?.querySelector('.dot')?.classList.remove('dot-muted');
      $('#connection-indicator')?.querySelector('.dot')?.classList.add('dot-live');
      const error = $('#global-error');
      if (error) error.hidden = true;
      text($('#last-refreshed'), `同步于 ${formatTime(Date.now())}`);
      renderAll();
    } catch (error) {
      state.loading = false;
      state.apiError = true;
      state.csrf = '';
      state.sourceError = asString(error?.message || '无法连接额度服务');
      $('#boot-screen').hidden = true;
      $('#app-shell').hidden = false;
      text($('#connection-text'), '连接失败');
      $('#connection-indicator')?.querySelector('.dot')?.classList.remove('dot-live');
      $('#connection-indicator')?.querySelector('.dot')?.classList.add('dot-muted');
      const box = $('#global-error');
      const message = $('#global-error-message');
      if (box) box.hidden = false;
      text(message, state.sourceError);
      renderAll();
      announce('无法连接额度服务');
    }
  }

  async function runCheck() {
    if (state.checking || state.saving || !state.csrf) return;
    state.checking = true;
    updateActions();
    const result = $('#check-result');
    text(result, '正在请求固定公开来源…');
    try {
      // 先等在途读取结束；写入期间暂停轮询，结束后只读一次新状态。
      if (statusRequest) await statusRequest;
      if (!state.csrf) throw new ApiError('请先恢复面板连接');
      const data = await apiRequest('quota/refresh', {
        method: 'POST',
        body: { csrf: state.csrf },
      });
      const count = asNumber(data.events_seen, 0);
      text(result, `检查完成，读取 ${count} 条记录。个人提醒不会因此被修改。`);
      toast('公开来源检查完成');
    } catch (error) {
      text(result, error.message || '检查失败');
      toast(error.message || '检查失败', true);
    } finally {
      state.checking = false;
      updateActions();
      await loadStatus(true);
    }
  }

  async function saveSettings(event) {
    event.preventDefault();
    if (state.saving || state.checking || !state.csrf || !state.settingsDirty) return;
    const input = $('#poll-interval');
    const value = Number(input?.value);
    if (!Number.isInteger(value) || value < 300 || value > 3600) {
      text($('#settings-error'), '检查间隔须为 300–3600 秒的整数');
      $('#settings-error').hidden = false;
      return;
    }
    state.saving = true;
    updateActions();
    try {
      if (statusRequest) await statusRequest;
      if (!state.csrf) throw new ApiError('请先恢复面板连接');
      const data = await apiRequest('quota/settings', {
        method: 'POST',
        body: { poll_interval: value, csrf: state.csrf },
      });
      text($('#settings-error'), '');
      $('#settings-error').hidden = true;
      state.settings = data.settings || { poll_interval: value };
      state.settingsDirty = Number(input.value) !== value;
      text($('#save-state'), state.settingsDirty ? '有未保存的修改' : '已保存');
      toast('检查间隔已保存');
      renderStats();
      if (state.page === 'settings') renderSettings();
    } catch (error) {
      text($('#settings-error'), error.message || '设置保存失败');
      $('#settings-error').hidden = false;
    } finally {
      state.saving = false;
      updateActions();
      await loadStatus(true);
    }
  }

  function bind() {
    $$('[data-go]').forEach((element) => {
      element.addEventListener('click', (event) => {
        event.preventDefault();
        go(element.dataset.go);
      });
    });
    $$('[data-action="refresh"]').forEach((button) =>
      button.addEventListener('click', () => loadStatus()),
    );
    $$('[data-action="theme-cycle"]').forEach((button) =>
      button.addEventListener('click', cycleTheme),
    );
    $$('[data-theme-choice]').forEach((button) =>
      button.addEventListener('click', () => applyTheme(button.dataset.themeChoice)),
    );
    $('#page-check')?.addEventListener('click', runCheck);
    $('#check-now')?.addEventListener('click', runCheck);
    $('#settings-form')?.addEventListener('submit', saveSettings);
    $('#poll-interval')?.addEventListener('input', () => {
      state.settingsDirty = true;
      updateActions();
      text($('#save-state'), '有未保存的修改');
    });
    $('#event-search')?.addEventListener('input', (event) => {
      state.search = event.target.value;
      renderEvents();
    });
    $$('[data-event-filter]').forEach((button) =>
      button.addEventListener('click', () => {
        state.eventFilter = button.dataset.eventFilter;
        $$('[data-event-filter]').forEach((item) =>
          item.setAttribute('aria-pressed', item === button ? 'true' : 'false'),
        );
        renderEvents();
      }),
    );
    $('#event-filters')?.addEventListener('keydown', (event) => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      const buttons = $$('[data-event-filter]');
      const index = buttons.indexOf(document.activeElement);
      const next = event.key === 'ArrowRight' ? index + 1 : index - 1;
      if (buttons[next]) {
        buttons[next].focus();
        buttons[next].click();
      }
    });
    window.addEventListener('hashchange', () => {
      const page = window.location.hash.replace(/^#/, '');
      go(PAGES.includes(page) ? page : 'overview');
    });
    window.matchMedia?.('(prefers-color-scheme: dark)').addEventListener?.('change', () => {
      if (state.theme === 'system') applyTheme('system');
    });
  }

  function start() {
    let chosen = 'system';
    try {
      chosen = localStorage.getItem(THEME_KEY) || 'system';
    } catch (_error) {
      // Keep the system default when local storage is blocked.
    }
    applyTheme(chosen);
    bind();
    const initial = window.location.hash.replace(/^#/, '');
    go(PAGES.includes(initial) ? initial : 'overview');
    loadStatus();
    const poll = () => {
      if (!document.hidden) loadStatus(true);
    };
    document.addEventListener('visibilitychange', poll);
    window.setInterval(poll, 20000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start, { once: true });
  } else {
    start();
  }
})();