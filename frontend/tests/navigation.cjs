// Run with Node, PLAYWRIGHT_PATH and HEADLESS_SHELL may point to local installs.
// Exercise App and its real control socket handler with in-memory, offline fixtures.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');
const frontend = path.resolve(__dirname, '..');
const { outputFiles } = require('esbuild').buildSync({
  stdin: { resolveDir: frontend, loader: 'jsx', contents: `
    import { createRoot } from 'react-dom/client';
    import App from './src/App';
    createRoot(document.getElementById('root')).render(<App />);
  ` },
  // Give component CSS imports an in-memory output next to the test entry.
  outfile: 'navigation.js', bundle: true, write: false, jsx: 'automatic',
  define: { 'process.env.NODE_ENV': '"production"' },
});
const bundle = outputFiles.find(file => file.path.endsWith('.js')).text;
const styles = outputFiles.filter(file => file.path.endsWith('.css'));

function fixtures() {
  localStorage.setItem('gamecraft_onboarding_done_v1', '1');
  const project = { id: 'fixture', name: 'QA', root: '/fixture' };
  const data = {
    '/api/config': { activeProjectId: project.id, projects: [project], engine: { geminiApiKeys: [] }, ui: {}, network: {}, updater: {} },
    '/api/sessions': { sessions: [{ id: 'chat-1', title: 'QA', project_id: project.id }] },
    '/api/genex/state': { board: { places: {}, picks: {}, notes: [], stickies: [] }, designItems: [], assetItems: [] },
    '/api/studio/status': { connected: false, studios: [] },
    '/api/map-editor/assets': { assets: [{ id: 'pine', name: '我的松树' }] },
    '/api/map-editor/state': { ok: true, state: { lockedObjects: { pine: true } } },
    '/api/evolution/status': { baseVersion: '0.10.3', recentLogs: [] },
    '/api/evolution/overlays/combined.css': '',
  };
  window.writes = [];
  window.bodies = {};
  window.answers = data;
  data['/api/map-editor/scatter/estimate'] = { ok: true, estimatedCount: 22, planId: 'test-plan', assetVersions: {pine:'v1'}, placements: [{ objectId: 'p1', name: '松树', pos: [0, 0, 0] }] };
  data['/api/map-editor/scatter/apply'] = { ok: false, error: '实机回读未完成' };
  data['/api/m4/creative-card/fixture'] = { ok: true, card: { mustPreserve: ['林间蓝光'], playerRole: '向导' } };
  data['/api/m4/creative-card'] = { ok: true };
  data['/api/m4/creative-card/fixture/evaluate'] = { ok: true, conflictsWithMustPreserve: ['林间蓝光'] };
  window.fetch = async (url, opts = {}) => {
    const key = new URL(url, location.href).pathname;
    if (opts.method && opts.method !== 'GET' && key !== '/api/control/heartbeat' && key !== '/api/workbench/context') writes.push([opts.method, key]);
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
  const timeoutMs = Number(process.env.NAV_TIMEOUT_MS) > 0 ? Number(process.env.NAV_TIMEOUT_MS) : 15000;
  const launchArgs = [
    '--use-gl=angle',
    '--use-angle=swiftshader',
    '--enable-unsafe-swiftshader',
    '--ignore-gpu-blocklist',
  ];
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.HEADLESS_SHELL || undefined,
    args: launchArgs,
  });
  try {
    const page = await browser.newPage({ offline: true, serviceWorkers: 'block', viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(timeoutMs);
    const errors = [];
    page.on('pageerror', err => { errors.push(err.message); console.error(err.stack); });
    await page.route('**/*', route => route.request().url() === 'https://fixture.invalid/'
      ? route.fulfill({ contentType: 'text/html', body: '<!doctype html><meta charset="utf-8"><div id="root"></div>' })
      : route.abort());
    await page.goto('https://fixture.invalid/');
    await page.evaluate(fixtures);
    for (const css of styles) await page.addStyleTag({ content: css.text });
    for (const file of ['styles.css', 'creator-tools.css']) {
      await page.addStyleTag({ content: fs.readFileSync(path.join(frontend, 'src', file), 'utf8') });
    }
    await page.addScriptTag({ content: bundle });
    await page.waitForFunction(() => window.ui && document.querySelector('.composer-input') && !document.querySelector('.mc-splash-overlay'));
    async function send(action, payload, ok = true, source = 'voice') {
      const result = await page.evaluate(async ({ action, payload, source }) => {
        window.ack = null;
        await control.onmessage({ data: JSON.stringify({ type: 'control_cmd', source, commandId: 'test', action, payload }) });
        return window.ack;
      }, { action, payload, source });
      console.log(action, result?.ok, result?.error || result?.title || '');
      assert.equal(result?.ok, ok);
      return result;
    }
    const shot = async name => {
      if (process.env.NAV_EVIDENCE) await page.screenshot({ path: path.join(process.env.NAV_EVIDENCE, name + '.png'), animations: 'disabled' });
    };
    const settings = tab => send('ui.open_settings_tab', { tab });
    if (process.env.STAGE_AGENT_ONLY) {
      const snapshot = () => send('agent.stage_snapshot', {}, true, 'editor_agent');
      await send('ui.toggle_panel', { panel: 'creator_workbench', open: true, tab: 'workbench' });
      await page.locator('.gc-stage-col canvas').waitFor();
      await page.waitForFunction(() => window.bodies['/api/workbench/context']?.stageFrameJpegB64);
      const blank = await snapshot();
      assert.deepEqual(blank.parts, []);
      await send('agent.stage_apply', {revision:blank.revision, parts:[
        {name:'Trunk',shape:'cylinder',pos:[0,2,0],size:[1,4,1],color:'#5c4033'},
        {name:'CanopyLower',shape:'ball',pos:[0,4,0],size:[3,3,3],color:'#2d6a4f'}
      ]},true,'editor_agent');
      const original = await snapshot();
      assert.equal(original.session, 'chat-1');
      assert.equal(original.project, 'fixture');
      assert.equal(original.parts[1].name, 'CanopyLower');
      const parts = original.parts.map((part, index) => index === 1 ? { ...part, color: '#aa3366' } : part);
      const update = { revision: original.revision, parts };
      for (const action of ['model_edit_part', 'model_add_part', 'model_set_parts', 'model_scale', 'model_tint', 'apply_to_live', 'entity_draft_patch']) {
        await send('ui.workbench_action', { action, parts }, false);
      }
      await send('agent.stage_apply', update, false);
      assert.deepEqual(await snapshot(), original);
      const after = await send('agent.stage_apply', update, true, 'editor_agent');
      assert.deepEqual(after.parts, parts);
      assert.notEqual(after.revision, original.revision);
      await send('agent.stage_apply', update, false, 'editor_agent');
      await page.getByText('撤销 Agent 预览修改').click();
      await page.waitForFunction(() => window.bodies['/api/workbench/context']?.stageParts[1]?.color === '#2d6a4f');
      assert.deepEqual((await snapshot()).parts, original.parts);
      await send('ui.navigate', { tab: 'map' });
      // Keep the camera and WebGL context across tab switches without showing a second editor.
      await page.locator('.gc-stage-col canvas').waitFor({state: 'hidden'});
      assert.equal(await page.locator('.gc-stage-col canvas').count(), 1);
      await send('agent.stage_apply', update, false, 'editor_agent');
      for (const [editor, change] of [
        ['vfx', { 'core.enabled': true, 'core.color': '#0099ff', 'core.intensity': 1.1, 'sparks.enabled':true, 'sparks.color':'#112233', 'sparks.rate': 60 }],
        ['entity', { WalkSpeed: 32, JumpHeight: 14 }],
        ['map', { maxItems: 2 }],
      ]) {
        await send('ui.toggle_panel', { panel: 'creator_workbench', open: true, tab: editor });
        await page.getByRole('button', { name: {vfx:'特效编辑器',entity:'实体角色配置器',map:'地图编辑器'}[editor], pressed:true }).first().waitFor();
        if (editor === 'map') await page.locator('.gc-asset-chip').first().waitFor();
        const initial = await snapshot();
        assert.equal(initial.editor, editor);
        if (editor === 'vfx') assert.equal(Object.entries(initial.values).some(([k,v])=>k.endsWith('.enabled') && v),false);
        const draft = { editor, revision: initial.revision, values: { ...initial.values, ...change } };
        if (editor === 'map') draft.placements = [1,2].map(index => ({objectId: 'tree'+index, pos:[index*8,0,4]}));
        await send('agent.stage_apply', draft, false);
        const applied = await send('agent.stage_apply', draft, true, 'editor_agent');
        assert.deepEqual(applied.values, draft.values);
        if (editor === 'map') assert.equal(await page.locator('svg[aria-label="地图落点预览"] circle').count(), 2);
        if (editor === 'entity') assert.match(await page.locator('.gc-stage-stats').innerText(), /移速 32.*14.0/);
        if (editor === 'vfx') assert.equal(await page.locator('.gc-vfx-layer input[type=color]').first().inputValue(), '#0099ff');
        await send('agent.stage_apply', draft, false, 'editor_agent');
        await page.getByText('撤销 Agent 预览修改').click();
        assert.deepEqual((await snapshot()).values, initial.values);
      }
      assert.deepEqual(errors, []);
      console.log('PASS stage agent, direct mutation refusals, revision conflict, render, undo and navigation');
      return;
    }
    const map = page.getByRole('button', { name: '预览撒点' });
    await page.waitForFunction(() => writes.some(([, url]) => url === '/api/mcp-gateway/active-session'));
    const baseline = await page.evaluate(() => writes);
    assert.ok(baseline.every(([method, path]) => method === 'POST' && path === '/api/mcp-gateway/active-session'));
    await settings('voice');
    await page.locator('.settings-nav-item.active').filter({ hasText: '语音' }).waitFor();
    await settings('map_editor');
    assert.equal(await map.isDisabled(), true);
    await page.getByText(/素材库（1）与批次撤销（0）/).waitFor();
    await shot('map');
    await send('ui.open_settings_tab', { tab: 'unknown_page' }, false);
    assert.equal(await map.isDisabled(), true);
    for (const [tab, name] of [['entity_inspector','实体角色配置器'], ['playable','可玩样板'], ['vfx','特效编辑器'], ['multi_engine','多引擎'], ['m4','M4 创意卡'], ['map-editor','地图编辑器']]) {
      await send('ui.navigate', { tab });
      await page.getByRole('navigation', { name: '核心编辑器' }).getByRole('button', { name, pressed: true }).waitFor();
    }
    await send('ui.toggle_panel', { panel: 'map_editor', open: false });
    assert.equal(await page.locator('.gc-creator').count(), 0);
    await send('ui.toggle_panel', { panel: 'map_editor', open: true });
    assert.equal(await map.isDisabled(), true);
    await send('ui.toggle_panel', { panel: 'evolution', open: true });
    await settings('map');
    assert.equal(await map.isDisabled(), true);
    assert.deepEqual(await page.evaluate(() => writes), baseline);
    await page.getByRole('button', {name:'我的松树', pressed: false}).click();
    await map.click();
    await page.getByText('预计可放置 22 件，尚未写入').waitFor();
    await page.getByRole('button', {name: '写入 Studio'}).click();
    assert.deepEqual(await page.evaluate(() => bodies['/api/map-editor/scatter/apply']),
      {planId:'test-plan', projectId:'fixture', assetVersions:{pine:'v1'}});
    await page.locator('.gc-wb-status').filter({hasText:/提交撒点批次 未完成.*实机回读未完成/}).waitFor();
    assert.equal(await page.getByText('整批撤销').isDisabled(), true);
    await send('ui.navigate', {tab: 'm4'});
    await page.waitForFunction(() => [...document.querySelectorAll('input')].some(x=>x.value==='林间蓝光'));
    await page.getByRole('button', { name: '保存创意卡' }).click();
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
    await page.getByText('整批撤销').click();
    assert.equal(await page.evaluate(()=>bodies['/api/map-editor/undo'].batchId),'trees');
    console.log('PASS map estimate, refusal, project card, stale session, progress, locked deck, map refresh and targeted undo');
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
}
run().catch(err => { console.error(err); process.exitCode = 1; });
