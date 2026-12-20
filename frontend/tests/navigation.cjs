// Run with Node, PLAYWRIGHT_PATH and HEADLESS_SHELL may point to local installs.
// Exercise App and its real control socket handler with in-memory, offline fixtures.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');
const frontend = path.resolve(__dirname, '..');
const bundle = require('esbuild').buildSync({
  stdin: { resolveDir: frontend, loader: 'jsx', contents: `
    import { createRoot } from 'react-dom/client';
    import App from './src/App';
    createRoot(document.getElementById('root')).render(<App />);
  ` },
  bundle: true, write: false, jsx: 'automatic',
  define: { 'process.env.NODE_ENV': '"production"' },
}).outputFiles[0].text;

function fixtures() {
  localStorage.setItem('mycraft_onboarding_done_v1', '1');
  const project = { id: 'fixture', name: 'QA', root: '/fixture' };
  const data = {
    '/api/config': { activeProjectId: project.id, projects: [project], engine: { geminiApiKeys: [] }, ui: {}, network: {}, updater: {} },
    '/api/sessions': { sessions: [{ id: 'chat-1', title: 'QA', project_id: project.id }] },
    '/api/genex/state': { board: { places: {}, picks: {}, notes: [], stickies: [] }, designItems: [], assetItems: [] },
    '/api/studio/status': { connected: false, studios: [] },
    '/api/map-editor/assets': { assets: [{ id: 'pine' }] },
    '/api/map-editor/state': { ok: true, state: { lockedObjects: { pine: true } } },
    '/api/evolution/status': { baseVersion: '0.10.3', recentLogs: [] },
    '/api/evolution/overlays/combined.css': '',
  };
  window.writes = [];
  window.bodies = {};
  window.answers = data;
  data['/api/map-editor/scatter/estimate'] = { ok: true, estimatedCount: 22 };
  data['/api/map-editor/scatter/apply'] = { ok: false, error: '实机回读未完成' };
  data['/api/m4/creative-card/fixture'] = { ok: true, card: { mustPreserve: ['林间蓝光'], playerRole: '向导' } };
  data['/api/m4/creative-card'] = { ok: true };
  data['/api/m4/creative-card/fixture/evaluate'] = { ok: true, conflictsWithMustPreserve: ['林间蓝光'] };
  window.fetch = async (url, opts = {}) => {
    const key = new URL(url, location.href).pathname;
    if (opts.method && opts.method !== 'GET' && key !== '/api/control/heartbeat') writes.push([opts.method, key]);
    if (opts.body) bodies[key] = JSON.parse(opts.body);
    if (key.endsWith('.css')) return new Response('');
    return Response.json(data[key] ?? { steps: [], messages: [], models: [], snapshots: [] });
  };
  Object.defineProperty(navigator, 'mediaDevices', { value: {
    getUserMedia: async () => { writes.push('mic'); throw Error('Unexpected mic request'); },
  } });
  window.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    constructor(url) {
      if (url.endsWith('/ws/events')) window.eventSocket = this;
      if (!url.endsWith('/ws/control')) return;
      window.control = this;
      setTimeout(() => this.onopen?.(), 0);
    }
    close() { this.readyState = 3; }
    send(s) {
      const msg = JSON.parse(s);
      if (msg.type === 'ui_state') window.ui = msg.state;
      if (msg.type === 'cmd_ack') window.ack = msg.result;
    }
  };
}

async function run() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.HEADLESS_SHELL || undefined });
  try {
    const page = await browser.newPage({ offline: true, serviceWorkers: 'block', viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(5500);
    const errors = [];
    page.on('pageerror', err => { errors.push(err.message); console.error(err.stack); });
    await page.route('**/*', route => route.request().url() === 'https://fixture.invalid/'
      ? route.fulfill({ contentType: 'text/html', body: '<!doctype html><meta charset="utf-8"><div id="root"></div>' })
      : route.abort());
    await page.goto('https://fixture.invalid/');
    await page.evaluate(fixtures);
    for (const file of ['styles.css', 'creator-tools.css']) {
      await page.addStyleTag({ content: fs.readFileSync(path.join(frontend, 'src', file), 'utf8') });
    }
    await page.addScriptTag({ content: bundle });
    await page.waitForFunction(() => window.ui && !document.querySelector('.mc-splash-overlay'));
    async function send(action, payload, ok = true) {
      const result = await page.evaluate(async ({ action, payload }) => {
        window.ack = null;
        await control.onmessage({ data: JSON.stringify({ type: 'control_cmd', source: 'voice', commandId: 'test', action, payload }) });
        return window.ack;
      }, { action, payload });
      console.log(action, JSON.stringify(payload), JSON.stringify(result));
      assert.equal(result?.ok, ok);
      return result;
    }
    const shot = async name => {
      if (process.env.NAV_EVIDENCE) await page.screenshot({ path: path.join(process.env.NAV_EVIDENCE, name + '.png'), animations: 'disabled' });
    };
    const settings = tab => send('ui.open_settings_tab', { tab });
    const map = page.getByRole('button', { name: '生成营地样板' });
    await page.waitForFunction(() => writes.some(([, url]) => url === '/api/mcp-gateway/active-session'));
    const baseline = await page.evaluate(() => writes);
    assert.ok(baseline.every(([method, path]) => method === 'POST' && path === '/api/mcp-gateway/active-session'));
    await settings('voice');
    await page.locator('.settings-nav-item.active').filter({ hasText: '语音' }).waitFor();
    await settings('map_editor');
    await map.click({ trial: true });
    await page.getByText(/统一素材库资产数: 1.*已锁定对象: 1/).waitFor();
    await shot('map');
    await send('ui.open_settings_tab', { tab: 'unknown_page' }, false);
    await map.click({ trial: true });
    for (const [tab, name] of [['entity_inspector','实体配置'], ['playable','可玩样板'], ['vfx','建模特效'], ['multi_engine','多引擎'], ['m4','创意卡'], ['map-editor','地图素材']]) {
      await send('ui.navigate', { tab });
      await page.getByRole('navigation', { name: '工作台页面' }).getByRole('button', { name, pressed: true }).waitFor();
    }
    await send('ui.toggle_panel', { panel: 'map_editor', open: false });
    assert.equal(await page.locator('.gc-creator').count(), 0);
    await send('ui.toggle_panel', { panel: 'map_editor', open: true });
    await map.click({ trial: true });
    await send('ui.toggle_panel', { panel: 'evolution', open: true });
    await settings('map');
    await map.click({ trial: true });
    assert.deepEqual(await page.evaluate(() => writes), baseline);
    await page.getByRole('button', {name: /撒点预估/}).click();
    await page.getByText('预计可放置 22 件，尚未写入').waitFor();
    await page.getByRole('button', {name: '执行撒点'}).click();
    await page.getByText(/执行区域撒点 未完成.*实机回读未完成/).waitFor();
    assert.equal(await page.getByText('撤销上一批').isDisabled(), true);
    await send('ui.navigate', {tab: 'm4'});
    await page.waitForFunction(() => [...document.querySelectorAll('input')].some(x=>x.value==='林间蓝光'));
    await page.getByText('保存创意卡').click();
    await page.getByLabel('提议涉及的要素').fill('蓝光');
    await page.getByText('评估扩展影响').click();
    await page.getByText(/涉及保留项.*林间蓝光/).waitFor();
    const sent = await page.evaluate(() => bodies);
    assert.equal(sent['/api/m4/creative-card'].projectId, 'fixture');
    assert.equal(sent['/api/m4/creative-card'].playerRole, '向导');
    assert.deepEqual(sent['/api/m4/creative-card/fixture/evaluate'].touches, ['蓝光']);
    const emit = async (state, sessionId='chat-1') => page.evaluate(([status, sessionId]) => {
      const proposal = {
        id: 'forest', sessionId, projectId:'fixture', utterance:'变出一片森林', brainMode:'forest', scope:'layout',
        status, outcome:status==='committed' ? '已核对 36 棵树' : '正在逐棵核对', selectedKey:'C',
        options:['A','B','C'].map(key=>({key,title:key+' 森林',tagline:'种树',deltas:['中心区域']}))
      };
      if (status==='committed') answers['/api/map-editor/state'] = {ok:true,batches:[
        {label:'其他工程的地图', status:'committed', meta:{projectId:'elsewhere'},objectIds:['other']},
        {label:'萤光密林', status:'committed', batchId:'trees', objectIds:Array(36).fill('id'),meta:{projectId:'fixture'}}
      ]};
      eventSocket.onmessage({data: JSON.stringify({type:'voice_proposal',proposal,focusPane:'spatial'})});
    }, [state, sessionId]);
    await emit('running','old-chat');
    await page.getByLabel('提议涉及的要素').waitFor();
    assert.equal(await page.locator('.vp-card').count(),0);
    await emit('running');
    await page.getByText('正在逐棵核对').waitFor();
    assert.equal(await page.locator('.vp-card button:disabled').count(),3);
    assert.ok(await page.getByTitle('关闭方案台').isDisabled());
    await emit('committed');
    await page.getByText(/萤光密林.*已核对 36 件/).waitFor();
    assert.equal(await page.getByText('其他工程的地图',{exact:false}).count(),0);
    await page.getByText('撤销本批').waitFor();
    assert.equal(await page.getByText(/涉及保留项.*林间蓝光/).count(), 0);
    assert.equal(await page.getByText('未采用').count(), 2);
    await shot('confirmed');
    await page.getByText('撤销上一批').click();
    assert.equal(await page.evaluate(()=>bodies['/api/map-editor/undo'].batchId),'trees');
    console.log('PASS map estimate, refusal, project card, stale session, progress, locked deck, map refresh and targeted undo');
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
}
run().catch(err => { console.error(err); process.exitCode = 1; });
