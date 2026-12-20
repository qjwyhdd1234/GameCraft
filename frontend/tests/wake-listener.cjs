// node --test tests/wake-listener.cjs (from frontend). No device or network access.
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const path = require("node:path");
const { buildSync } = require("esbuild");

const code = buildSync({
  entryPoints: [path.resolve(__dirname, "../src/hooks/siriWakeUtils.ts")],
  bundle: true, platform: "browser", format: "cjs", write: false,
}).outputFiles[0].text;
const tick = () => new Promise(resolve => setImmediate(resolve));
const reply = (data, status = 200) => ({ ok: status === 200, status, json: async () => data });
const hit = { ok: true, woke: true, remainder: "打开项目" };

function harness({ sr = "local", resumeError, failSetup, respond = () => reply(hit) } = {}) {
  const h = { calls: [], wakes: [], errors: [], nodes: [], starts: 0, aborts: 0, stops: 0, closes: 0, resumes: 0 };
  const node = () => {
    const n = { connect() {}, disconnect() { n.disconnected = true; } };
    h.nodes.push(n);
    return n;
  };
  class Context {
    state = "suspended";
    sampleRate = 48000;
    async resume() {
      h.resumes++;
      if (resumeError) throw new Error(resumeError);
      this.state = "running";
    }
    createMediaStreamSource() { return node(); }
    createScriptProcessor() {
      if (failSetup) throw new Error("setup failed");
      return h.proc = node();
    }
    createGain() { return Object.assign(node(), { gain: {} }); }
    async close() { h.closes++; }
  }
  class Recognition {
    constructor() {
      h.rec = this;
      if (sr === "local") this.processLocally = false;
    }
    start() { h.starts++; }
    abort() { h.aborts++; }
  }
  let now = 0;
  const track = { stop() { h.stops++; } };
  const module = { exports: {} };
  vm.runInNewContext(code, {
    module, AbortController, performance: { now: () => now },
    setTimeout(fn) { return h.timer = fn; },
    clearTimeout(id) { if (id === h.timer) h.timer = null; },
    window: { webkitAudioContext: Context, webkitSpeechRecognition: sr && Recognition },
    navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [track] }) } },
    fetch(url, init) {
      h.calls.push({ url, ...init });
      return respond(h.calls.length);
    },
  });
  h.match = module.exports.matchClientWakeWord;
  h.start = onWake => module.exports.createStandbyListener({
    getWakeWords: () => [],
    downsample: input => Int16Array.from({ length: input.length / 3 }, (_, i) => input[i * 3] * 32767),
    onLevel() {}, onWake: onWake || (text => h.wakes.push(text)), onError: message => h.errors.push(message),
  });
  h.feed = (amplitude, count) => {
    const samples = new Float32Array(2048).fill(amplitude);
    for (let i = 0; i < count; i++) {
      now += 2048 / 48;
      h.proc.onaudioprocess({ inputBuffer: { getChannelData: () => samples } });
    }
  };
  h.say = () => { h.feed(0.009, 4); h.feed(0, 14); };
  h.released = () => {
    assert.equal(h.timer, null);
    assert.equal(h.stops, 1);
    assert.equal(h.closes, 1);
    assert.ok(h.nodes.every(n => n.disconnected));
    if (h.proc) assert.equal(h.proc.onaudioprocess, null);
  };
  return h;
}

test("silent local SR still probes short quiet speech with pre-roll, ignoring clicks", async () => {
  const h = harness();
  const handle = await h.start();
  assert.equal(h.resumes, 1);
  assert.equal(h.starts, 1);
  assert.equal(h.rec.processLocally, true);
  h.feed(0.05, 1);
  h.feed(0, 30);
  assert.equal(h.calls.length, 0);
  h.feed(0.003, 2);
  h.say();
  await tick();
  assert.equal(h.calls.length, 1);
  const call = h.calls[0];
  assert.equal(call.url, "/api/voice-live/wake-probe");
  assert.equal(call.method, "POST");
  const pcm = new Int16Array(call.body);
  assert.ok(pcm.length >= 2400 && pcm.includes(98) && pcm.includes(294));
  assert.deepEqual(h.wakes, ["打开项目"]);
  assert.equal(h.aborts, 1);
  handle.stop();
  h.released();
});

test("SR without local-only mode never starts, long speech keeps its first frame", async () => {
  const h = harness({ sr: "legacy" });
  await h.start();
  assert.equal(h.starts, 0);
  h.feed(0.05, 1);
  h.feed(0.02, 90);
  h.feed(0, 14);
  await tick();
  const pcm = new Int16Array(h.calls[0].body);
  assert.equal(pcm[0], 1638);
  assert.ok(pcm.length > 3.8 * 16000);
  h.released();
});

test("SR failure leaves local listening active and continuous speech is bounded", async () => {
  const h = harness();
  await h.start();
  h.rec.onerror({ error: "audio-capture" });
  h.feed(0.02, 150);
  await tick();
  assert.equal(h.calls.length, 1);
  assert.deepEqual(h.wakes, ["打开项目"]);
  h.released();
});

for (const mode of ["stop", "SR"]) {
  test(mode + " cancels a pending probe and ignores stale callbacks", async () => {
    let finish;
    const h = harness({ respond: () => new Promise(resolve => { finish = resolve; }) });
    const handle = await h.start();
    const emit = h.rec.onresult;
    const result = (text, isFinal) => ({ resultIndex: 0, results: [{ isFinal, 0: { transcript: text } }] });
    emit(result("Hey Jarvi", false));
    assert.deepEqual(h.wakes, []);
    h.say();
    if (mode === "stop") handle.stop();
    else emit(result("Hey Jarvi, Open My File", true));
    assert.ok(h.calls[0].signal.aborted);
    emit(result("贾维，重复", true));
    finish(reply(hit));
    await tick();
    handle.stop();
    assert.deepEqual(h.wakes, mode === "stop" ? [] : ["Open My File"]);
    assert.deepEqual(h.errors, []);
    h.released();
  });
}

test("queued speech survives a slow probe, ASR, HTTP and transport errors are surfaced", async () => {
  let finish;
  const responses = [
    () => new Promise(resolve => { finish = resolve; }),
    () => reply({ ok: true, woke: false, asrBackend: "local_model_missing" }),
    () => reply({ ok: false, woke: false, asrBackend: "sensevoice_empty", error: "ASR 未就绪" }),
    () => reply({ detail: "服务不可用" }, 503),
    () => { throw new Error("offline"); },
    () => reply({ woke: false, asrBackend: "sensevoice_empty" }),
    () => reply(hit),
  ];
  const h = harness({ sr: null, respond: () => responses.shift()() });
  await h.start();
  h.say();
  h.say();
  assert.equal(h.calls.length, 1);
  finish(reply({ woke: false, asrBackend: "local_model_missing" }));
  await tick();
  assert.equal(h.calls.length, 2);
  assert.equal(h.errors.length, 1);
  assert.match(h.errors[0], /模型/);
  for (let i = 0; i < 5; i++) { h.say(); await tick(); }
  assert.deepEqual(h.errors.slice(1, 3), ["ASR 未就绪", "服务不可用"]);
  assert.match(h.errors[3], /offline/);
  assert.equal(h.errors.length, 4);
  assert.deepEqual(h.wakes, ["打开项目"]);
  h.released();
});

test("failed resume or partial audio graph setup releases the stream", async () => {
  for (const options of [{ resumeError: "resume failed" }, { failSetup: true }]) {
    const h = harness(options);
    await assert.rejects(h.start(), /failed/);
    h.released();
    assert.equal(h.starts, 0);
  }
});

test("timed-out probe reports once, ignores a late hit and accepts a retry", async () => {
  let finish;
  const h = harness({ respond: n => n === 1 ? new Promise(resolve => { finish = resolve; }) : reply(hit) });
  await h.start();
  h.say();
  h.timer();
  assert.equal(h.calls[0].signal.aborted, true);
  finish(reply(hit));
  await tick();
  assert.deepEqual(h.wakes, []);
  assert.deepEqual(h.errors, ["唤醒检测超时"]);
  h.say();
  await tick();
  assert.deepEqual(h.wakes, ["打开项目"]);
  h.released();
});

test("homophones require a supported name and an action", () => {
  const { match } = harness();
  assert.equal(match("黑甲为打开地图编辑器。").remainder, "打开地图编辑器。");
  assert.equal(match("假为打开设置。").remainder, "打开设置。");
  assert.equal(match("假为打开设置。", ["史蒂夫"]), null);
  assert.equal(match("假为"), null);
  assert.equal(match("黑甲为主色"), null);
});

test("wake handoff keeps only follow-up speech without opening another mic", async () => {
  let resolve, capture;
  const h = harness({ respond: () => new Promise(r => { resolve = r; }) });
  const handle = await h.start(() => { capture = handle.take(); });
  h.say();
  h.feed(0.02, 5);
  resolve(reply(hit));
  await tick();
  assert.ok(capture);
  assert.equal(handle.take(), undefined);
  handle.stop();
  assert.equal(h.stops, 0);
  assert.equal(h.closes, 0);
  assert.equal(h.timer, null);
  assert.equal(h.aborts, 1);
  assert.ok(!capture.pending.some(frame => frame.includes(294)));
  assert.equal(capture.pending.filter(frame => frame.includes(655)).length, 5);
  h.feed(0.03, 1);
  assert.ok(capture.pending.at(-1).includes(983));
  h.feed(0, 120);
  assert.ok(capture.pending.length <= 71);
});

test("short Mandarin and bilingual wake names stay within the chosen preset", () => {
  const { match } = harness();
  for (const name of ["甲鱼", "驾鱼", "甲ia鱼", "Jia Wei.", "黑甲为"]) {
    assert.equal(match(name).remainder, "");
    assert.equal(match(name, ["Steve"]), null);
  }
  assert.equal(match("甲鱼汤怎么做"), null);
  assert.equal(match("Hey, Steve.", ["Steve"]).remainder, "");
  assert.equal(match("heyte把界面切成暗色。", ["Steve"]).remainder, "把界面切成暗色。");
  assert.equal(match("heyte", ["Steve"]), null);
});
