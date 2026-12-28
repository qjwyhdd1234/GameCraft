// Run with Node. PLAYWRIGHT_PATH and HEADLESS_SHELL can point to local installs.
const fs = require('node:fs');
const path = require('node:path');
const esbuild = require('esbuild');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

const frontend = path.resolve(__dirname, '..');
const bundle = esbuild.buildSync({
  stdin: { resolveDir: frontend, loader: 'jsx', contents: `
    import { useState } from 'react';
    import { createRoot } from 'react-dom/client';
    import { DynamicIsland } from './src/components/DynamicIsland';
    import { useNativeVoice } from './src/hooks/useNativeVoice';

    const noop = () => {};
    function Sample() {
      const [ui, setUI] = useState({});
      const { open = false, diff = 0, approval, external = false } = ui;
      const [cfg, setCfg] = useState({
        engine: 'fusion_auto', liveModel: 'gemini-live-1', hasGeminiKey: true,
        wakeWordEnabled: true, wakeChimeEnabled: false, ttsEnabled: false,
      });
      const status = { settings: cfg, yieldedToExternal: external };
      const controller = useNativeVoice({ liveStatus: status, onToast: noop, onStatusRefresh: noop });
      const pending = [{ id: 'test', title: '测试审批' }];
      Object.assign(window, { controller, cfg, setCfg, setUI });
      return <DynamicIsland open={open} onToggle={() => setUI({ open: !open })} onClose={() => setUI({})}
        builds={{ steps: [] }} diffCount={diff} needsYouCount={0} workingCount={0} workersTotal={0}
        leftViewMode="unified" themePref="system"
        voiceStatus={{ externalVoiceActive: external, pendingApprovals: approval === 'voice' ? pending : [] }}
        mcpStatus={{ pendingApprovals: approval === 'mcp' ? pending : [] }}
        voiceLiveStatus={status} nativeVoice={controller}
        onUpdateVoiceLiveConfig={async patch => setCfg(prev => ({ ...prev, ...patch }))} />;
    }
    window.root = createRoot(document.getElementById('root'));
    window.root.render(<Sample />);
  ` },
  define: { 'process.env.NODE_ENV': '"production"' },
  bundle: true, write: false, jsx: 'automatic',
}).outputFiles[0].text;

function mockVoice() {
  // Count at acquisition too, so a transient second track cannot escape a later snapshot.
  window.mic = { live: 0, peak: 0, opens: 0 };
  Object.defineProperty(navigator, 'mediaDevices', { value: {
    async getUserMedia() {
      mic.opens++;
      mic.peak = Math.max(mic.peak, ++mic.live);
      const track = {
        readyState: 'live',
        stop() {
          if (this.readyState === 'live') mic.live--;
          this.readyState = 'ended';
        },
      };
      return { getTracks: () => [track], getAudioTracks: () => [track] };
    },
  } });
  // The production hook only auto-enters wake-word standby when the browser
  // already reports microphone permission as granted. Keep this probe focused
  // on the voice lifecycle by modeling that explicit host permission state.
  Object.defineProperty(navigator, 'permissions', { value: {
    query: async () => ({ state: 'granted' }),
  }, configurable: true });
  const node = () => ({ connect() {}, disconnect() {}, gain: { value: 0 } });
  window.AudioContext = class {
    state = 'running';
    sampleRate = 16000;
    createGain = node;
    createScriptProcessor = node;
    createMediaStreamSource = node;
    async close() { this.state = 'closed'; }
  };
  window.SpeechRecognition = window.webkitSpeechRecognition = undefined;
  window.WebSocket = class {
    static OPEN = 1;
    readyState = 0;
    constructor(url) {
      if (!url.endsWith('/ws/voice-live')) throw new Error('Unexpected WebSocket');
      window.socket = this;
      setTimeout(() => {
        if (this.readyState !== 0) return;
        this.readyState = 1;
        this.onopen?.();
      }, 10);
    }
    close() { this.readyState = 3; this.onclose?.(); }
    send() {}
    receive(message) { this.onmessage({ data: JSON.stringify(message) }); }
  };
}

async function run() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.HEADLESS_SHELL || undefined });
  try {
    const page = await browser.newPage({ offline: true, serviceWorkers: 'block' });
    page.setDefaultTimeout(3000);
    const failures = [];
    const check = (name, ok, details) => {
      console.log(ok ? 'PASS' : 'FAIL', name, JSON.stringify(details));
      if (!ok) failures.push(name);
    };
    page.on('pageerror', error => check('pageerror', false, error.message));
    await page.route('**/*', route => route.abort());
    await page.setContent('<div id="root"></div>');
    await page.evaluate(mockVoice);
    await page.addStyleTag({ content: fs.readFileSync(path.join(frontend, 'src/styles.css'), 'utf8') });
    await page.addScriptTag({ content: bundle });

    const ui = props => page.evaluate(props => setUI(props), props);
    const model4 = /^(?:gemini[- ])?4[- ]live$/i;
    const click = name => page.getByRole('button', { name, exact: true }).click();
    async function tracks(name, expected, opens) {
      // Allow the hook's delayed standby/reconnect timer to run before checking for leaks.
      await page.waitForTimeout(350);
      const s = await page.evaluate(() => ({
        ...mic, active: controller.active, standby: controller.standby, connecting: controller.connecting,
      }));
      const mode = s.active ? 'active' : s.standby ? 'standby' : 'off';
      const ok = expected === 'on' ? mode !== 'off' : mode === expected;
      check(name, ok && !s.connecting && !(s.active && s.standby) && s.peak === 1 &&
        s.live === Number(expected !== 'off') && (opens === undefined || s.opens === opens), s);
      return s.opens;
    }
    async function change(label, key, value) {
      await click(label);
      await page.waitForFunction(([key, value]) => cfg[key] === value, [key, value]);
    }

    await page.waitForFunction(() => window.controller?.standby);
    await tracks('initial', 'standby');
    await page.locator('.di-mic-btn').click();
    await page.waitForFunction(() => controller.active);
    await tracks('wake', 'active', 1);
    await page.evaluate(() => {
      socket.receive({ type: 'vad', speaking: false });
      socket.receive({ type: 'asr_empty', reason: 'voiceprint', error: '声纹未匹配，未执行指令。' });
    });
    const compact = page.locator('.di-vc-body');
    await compact.filter({ hasText: '声纹未匹配' }).waitFor();
    check('voiceprint rejection clears pending turn', await page.evaluate(() => !controller.waitingForReply));
    await page.evaluate(() => {
      socket.receive({ type: 'vad', speaking: true });
      socket.receive({ type: 'vad', speaking: false });
      socket.receive({ type: 'recognized', text: '能听到吗' });
    });
    await compact.filter({ hasText: '能听到吗' }).waitFor();
    check('retry shows recognized speech', !(await compact.innerText()).includes('声纹未匹配'));
    await page.evaluate(() => socket.receive({ type: 'reply', spokenSummary: '能听到。' }));
    await compact.filter({ hasText: '能听到。' }).waitFor();
    await page.evaluate(() => {
      socket.receive({ type: 'transcript', text: '把界面', liveInput: true, append: true, decision: 'execute' });
      socket.receive({ type: 'transcript', text: '切成暗色', liveInput: true, append: true, decision: 'execute' });
    });
    await compact.filter({ hasText: '把界面切成暗色' }).waitFor();
    check('Live input replaces previous answer', !(await compact.innerText()).includes('能听到。'));
    await page.evaluate(() => {
      socket.receive({ type: 'ai_transcript', text: '好的' });
      socket.receive({ type: 'hot_window_closed', reason: 'bystander_voiceprint_detected' });
    });
    await compact.filter({ hasText: '声纹未匹配' }).waitFor();
    check('Live voiceprint rejection stops pending response',
      await page.evaluate(() => !controller.aiStreaming && !controller.waitingForReply));

    for (const [name, props] of Object.entries({
      plain: {}, diff: { diff: 1 }, voice: { approval: 'voice' }, mcp: { approval: 'mcp' },
    })) {
      await ui(props);
      for (const type of ['ai_transcript', 'reply']) {
        const text = name + ' ' + type;
        await page.evaluate(({ type, text }) => {
          if (type === 'reply') socket.receive({ type: 'ai_transcript_done' });
          socket.receive(type === 'reply' ? { type, spokenSummary: text } : { type, text });
        }, { type, text });
        await page.waitForFunction(text => controller.aiTranscript === text, text);
        const body = page.locator('.di-vc-body');
        check(text, await body.isVisible() && await body.innerText() === text, await body.allTextContents());
      }
    }

    const foreground = await page.evaluate(() => {
      const overlay = document.createElement("div");
      overlay.style.cssText = "position:fixed;inset:0;z-index:1200;backdrop-filter:blur(8px)";
      document.body.appendChild(overlay);
      const text = document.querySelector(".di-vc-body");
      const rect = text.getBoundingClientRect();
      const visible = text.contains(document.elementFromPoint(rect.left + 8, rect.top + 5));
      overlay.remove();
      return visible;
    });
    check("caption above workbench overlay", foreground, foreground);

    await ui({ external: true });
    await tracks('external takeover', 'off');
    await ui({ open: true });
    await tracks('external release', 'standby');
    await click('立即唤醒');
    await page.waitForFunction(() => controller.active);
    await click('彻底关麦');
    const opens = await tracks('manual stop', 'off');
    await change('纯 Live', 'engine', 'gemini_live');
    await change(model4, 'liveModel', 'gemini-4-live');
    await tracks('config while stopped', 'off', opens);
    await change('融合全速', 'engine', 'fusion_auto');
    await change('Live 1', 'liveModel', 'gemini-live-1');
    await tracks('restore while stopped', 'off', opens);

    await click('开麦');
    await click('立即唤醒');
    await tracks('manual restart', 'active');
    await change('纯 Live', 'engine', 'gemini_live');
    await tracks('pure Live', 'on');
    await change(model4, 'liveModel', 'gemini-4-live');
    await tracks('gemini-4-live', 'on');
    // Simulate an automatic fallback arriving through refreshed settings, without a click.
    await page.evaluate(() => setCfg(prev => ({ ...prev, liveModel: 'gemini-live-1' })));
    await page.waitForFunction(() => cfg.liveModel === 'gemini-live-1');
    await tracks('automatic model fallback', 'on');
    await change('融合全速', 'engine', 'fusion_auto');
    await tracks('fusion_auto', 'on');
    await page.evaluate(() => root.unmount());
    const final = await page.evaluate(() => mic);
    check('unmount', final.live === 0, final);
    if (failures.length) throw new Error('Voice regressions: ' + failures.join(', '));
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
