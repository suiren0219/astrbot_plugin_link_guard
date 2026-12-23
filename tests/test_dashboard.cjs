'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const dashboard = path.join(__dirname, '..', 'views', 'dashboard');
const html = fs.readFileSync(path.join(dashboard, 'index.html'), 'utf8');
const script = fs.readFileSync(path.join(dashboard, 'app.js'), 'utf8');
const tick = () => new Promise((resolve) => setImmediate(resolve));

// 用真实页面的 id 匹配控件，仅模拟脚本需要的 DOM 和异步 Bridge。
function mount() {
  function element() {
    return {
      dataset: {}, children: [], classList: { add() {}, remove() {} },
      append(...list) { this.children.push(...list); },
      replaceChildren() { this.children = []; },
      querySelector() { return null; },
      setAttribute() {},
      addEventListener(name, handler) { this[name] = handler; },
    };
  }
  const nodes = Object.fromEntries([...html.matchAll(/\sid="([^"]+)"/g)].map(([, id]) => [id, element()]));
  const refresh = element();
  const document = {
    ...element(), documentElement: element(), readyState: 'complete', hidden: false,
    createElement: element, createElementNS: element,
    querySelector: (key) => nodes[key.slice(1)] || null,
    querySelectorAll: (key) => key === '[data-action="refresh"]' ? [refresh] : [],
  };
  const gets = [];
  const posts = [];
  const request = (queue) => (route, body) => new Promise((resolve, reject) => {
    queue.push({ route, body, resolve, reject });
  });
  const window = {
    location: { hash: '#settings' },
    AstrBotPluginView: { apiGet: request(gets), apiPost: request(posts) },
    scrollTo() {}, setTimeout() {}, addEventListener() {},
    setInterval(handler) { this.poll = handler; },
  };
  vm.runInNewContext(script, { window, document, URL });
  return { nodes, refresh, window, document, gets, posts };
}

const snapshot = (seconds) => ({
  version: '9.9.9', csrf: 'fixture', settings: { poll_interval: seconds },
  sources: [{ name: 'agyresets_mcp', status: 'partial' }], events: [],
});

test('重叠的读取合并，隐藏时暂停，离线保留上次同步时间', async () => {
  const { nodes, window, refresh, gets, document } = mount();
  window.poll();
  const read = refresh.click();
  assert.equal(gets.length, 1);
  assert.equal(gets[0].route, 'quota/status');
  gets[0].resolve(snapshot(900));
  await read;
  assert.equal(nodes['runtime-version'].textContent, 'v9.9.9');
  assert.match(nodes['settings-version'].textContent, /^v9\.9\.9/);
  assert.equal(nodes['guide-status'].textContent, '部分数据');
  document.hidden = true;
  document.visibilitychange();
  window.poll();
  assert.equal(gets.length, 1);
  nodes['last-refreshed'].textContent = '上次成功时间';
  document.hidden = false;
  document.visibilitychange();
  gets[1].reject(new Error('离线'));
  await tick();
  assert.equal(nodes['last-refreshed'].textContent, '上次成功时间');
  assert.equal(nodes['guide-status'].textContent, '面板未连接');
  assert.equal(nodes['page-check'].disabled, true);
});

test('保存等待在途读取；保存中再次编辑不会被回读覆盖', async () => {
  const { nodes, window, gets, posts } = mount();
  gets[0].resolve(snapshot(900));
  await tick();
  window.poll();
  const input = nodes['poll-interval'];
  input.value = '600';
  input.input();
  const save = nodes['settings-form'].submit({ preventDefault() {} });
  assert.equal(posts.length, 0);
  gets[1].resolve(snapshot(900));
  await tick();
  assert.equal(posts[0].route, 'quota/settings');
  assert.equal(posts[0].body.poll_interval, 600);
  input.value = '1200';
  input.input();
  window.poll();
  await nodes['check-now'].click();
  assert.equal(nodes['save-settings'].disabled, true);
  assert.equal(posts.length, 1);
  assert.equal(gets.length, 2);
  posts[0].resolve({ ok: true, settings: { poll_interval: 600 } });
  await tick();
  assert.equal(gets.length, 3);
  gets[2].resolve(snapshot(600));
  await save;
  assert.equal(input.value, '1200');
  assert.equal(nodes['save-settings'].disabled, false);
  assert.equal(nodes['runtime-interval'].textContent, '600 秒');
});

test('两个立即检查按钮共用一次写入，署名本身不计入全体重置', async () => {
  const { nodes, window, gets, posts } = mount();
  gets[0].resolve(snapshot(900));
  await tick();
  const check = nodes['page-check'].click();
  await nodes['check-now'].click();
  window.poll();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].route, 'quota/refresh');
  assert.equal(gets.length, 1);
  posts[0].resolve({ ok: true, events_seen: 2 });
  await tick();
  const event = { scope: 'all', kind: 'temporary_reset', state: 'reported', provider: 'codex' };
  gets[1].resolve({ ...snapshot(900), events: [
    { ...event, evidence: [{ evidence_kind: 'attribution', source_url: 'https://agyresets.com/' }] },
    { ...event, evidence: [{ evidence_kind: 'linked_post', evidence_url: 'https://x.com/example/status/1' }] },
  ] });
  await check;
  assert.equal(nodes['count-global-events'].textContent, '1');
  assert.equal(nodes['count-events'].textContent, '2');
  assert.equal(nodes['recent-events'].children.length, 1);
  assert.equal(nodes['check-now'].disabled, false);
});
