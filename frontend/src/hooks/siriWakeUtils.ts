import { getAuthHeaders } from "../api";
import { concatInt16 } from "./onboardingMic";

export type WakePresetId = "jarvi" | "steve" | "gamecraft";
export const WAKE_WORD_PRESETS: Record<WakePresetId, { label: string; short: string; words: string[] }> = {
  jarvi: { label: "贾维 · Jarvi", short: "贾维", words: ["贾维", "嘿贾维", "你好贾维", "贾维斯", "嘿贾维斯", "Jarvi", "Hey Jarvi", "Hi Jarvi"] },
  steve: { label: "史蒂夫 · Steve", short: "史蒂夫", words: ["史蒂夫", "嘿史蒂夫", "你好史蒂夫", "Steve", "Hey Steve", "Hi Steve"] },
  gamecraft: { label: "GameCraft", short: "GameCraft", words: ["GameCraft", "嘿GameCraft", "Hey GameCraft", "Hi GameCraft", "Game Craft"] },
};
export const DEFAULT_WAKE_WORDS = WAKE_WORD_PRESETS.jarvi.words;
const WAKE_PREFIX_HOMOPHONES: Record<string, string[]> = {
  "嘿": ["黑", "嗨", "哈", "海", "哎", "诶"],
};
const WAKE_HOMOPHONE_MAP: Record<string, string[]> = {
  "贾维": [
    "佳维", "家维", "嘉维", "加维", "甲维", "假维",
    "贾威", "贾伟", "贾卫", "贾唯", "贾微", "贾为", "贾位", "贾炜", "贾玮",
    "佳伟", "嘉伟", "家伟", "加伟", "甲伟", "假伟",
    "佳威", "嘉威", "家威", "加威", "甲威", "假威",
    "嘉为", "佳为", "加为", "甲为", "家为",
    "佳卫", "嘉卫", "家卫", "甲卫",
    "贾维斯", "佳维斯", "家维斯", "嘉维斯", "加维斯", "甲维斯", "假维斯",
    "贾威斯", "贾伟斯", "贾为斯", "价维斯",
  ],
  "jarvi": ["jarvy", "jarvee", "jarvie", "javi", "jarvis"],
  "史蒂夫": ["斯蒂夫", "史提夫", "施蒂夫", "史地夫", "世蒂夫", "师蒂夫", "史蒂芙", "斯蒂芙", "是蒂夫", "石蒂夫", "司蒂夫", "时蒂夫", "史迪夫", "斯迪夫", "史弟夫", "斯提夫", "斯地夫", "狮蒂夫"],
  "steve": ["steev", "steeve", "stiv", "stev", "steef", "stieve", "steave"],
};

function cleanJarviBpeBleed(text: string): string {
  let s = (text || "").trim();
  if (!s) return s;
  s = s.replace(/([贾假甲加嘉家佳嫁驾价夹])(?:ia|ya|a)\s*([维为威伟卫微唯危味位尾韦围违])/gi, "$1$2");
  s = s.replace(/([贾假甲加嘉家佳嫁驾价夹])(?:ia|ya|a)?\s*wei\b/gi, "贾维");
  s = s.replace(/([嘿黑嗨哈海])[yie]\s*([贾假甲加嘉家佳嫁驾价夹])/gi, "$1$2");
  return s;
}
const SLEEP_EXACT = new Set(["停", "停下", "停一下", "停止", "停吧", "停下来", "快停", "快停下", "先停", "先停下", "先停一下", "别说了", "别讲了", "别做了", "别弄了", "别动了", "先别说了", "可以停了", "打住", "住手", "住口", "暂停", "暂停一下", "取消", "算了", "闭嘴", "闭麦", "关麦", "好了", "好了好了", "行了", "行了行了", "可以了", "够了", "退出", "退出吧", "退出了", "先退出", "退出语音", "退出对话", "退出监听", "退出聆听", "退出助手", "退出语音助手", "帮我退出", "关闭语音助手", "关掉语音助手", "结束", "结束了", "结束吧", "先结束", "先退下", "先待机", "回待机吧", "进入待机", "进入休眠", "退下", "退下吧", "下去吧", "拜拜", "再见", "休息", "休息吧", "先休息", "先这样", "先这样吧", "就这样", "就这样吧", "不用了", "不需要了", "没事了", "没别的事了", "回去吧", "待机", "回待机", "休眠", "关闭语音", "关掉语音", "停止聆听", "停止监听", "结束对话", "结束语音", "晚安", "stop", "stopit", "stopnow", "stoplistening", "halt", "pause", "cancel", "abort", "quit", "exit", "shutup", "quiet", "silence", "enough", "thatsenough", "alldone", "done", "nevermind", "nvm", "dismiss", "standby", "sleep", "gotosleep", "rest", "bye", "byebye", "goodbye", "seeya", "goodnight"]);
const SLEEP_SUFFIXES: string[] = ["停下", "停一下", "停止", "停吧", "停下来", "别说了", "别讲了", "别做了", "打住", "住手", "暂停", "取消", "算了", "闭嘴", "闭麦", "关麦", "退出", "退出吧", "退出了", "退出语音", "退出对话", "退出监听", "退出聆听", "退出助手", "结束语音", "进入待机", "进入休眠", "退下", "拜拜", "再见", "休息吧", "先这样", "关闭语音", "关掉语音", "停止聆听", "停止监听", "结束对话", "不用了", "没事了", "回去吧", "回待机", "休眠", "stop", "stopnow", "stoplistening", "cancel", "pause", "sleep", "standby", "dismiss", "bye", "goodbye", "nevermind"];

export function normWakeText(t: string): string {
  return (t || "").trim().toLowerCase().replace(/[\s,，。！？!?、;；:："'“”‘’\-_.~～]+/g, "");
}

export function matchClientWakeWord(text: string, wakeWords?: string[]): { matched: string; remainder: string } | null {
  const raw = cleanJarviBpeBleed(text);
  if (!raw) return null;
  const nfRaw = normWakeText(raw);
  if (nfRaw.includes("加微信")) return null;
  const list = (wakeWords && wakeWords.length ? wakeWords : DEFAULT_WAKE_WORDS).map((w) => w.trim()).filter(Boolean);
  if (list.includes("史蒂夫") || list.includes("Steve")) {
    if (!list.includes("Hey Steve")) list.push("Hey Steve");
    const joined = raw.match(/^hey[\s,，]*(?:te|stiv|stee?v)[\s,，。!！]*(?=请|帮我|打开|关闭|切换|把界面|你能听|能听)/i);
    if (joined) return { matched: "Hey Steve", remainder: raw.slice(joined[0].length).trim() };
  }
  if ((list.includes("贾维") || list.includes("甲鱼")) &&
      /^(?:嘿|黑|嗨|哈|海|哎|诶|你好|您好|hey|hi)?(?:甲ia鱼|[甲贾驾][鱼余于]|驾驭|[jx]iayuu?)$/.test(nfRaw)) {
    return { matched: list.includes("甲鱼") ? "甲鱼" : "贾维", remainder: "" };
  }
  if (list.includes("贾维")) {
    if (/^(?:嘿|黑|嗨|哈|海|哎|诶|你好|您好|hey|hi)?(?:jiawei|xiawei|jarv(?:is)?|jharv|(?:价为|价位|解为|姐为|姐维|姐喂|解喂|嘉位|佳位|家位|甲位|加位|假位|贾违|贾围|贾尾|假微|甲微)[斯丝思师]?)$/.test(nfRaw)) {
      return { matched: "贾维", remainder: "" };
    }
    if (/^(?:嘿|黑|嗨|哈|海|哎|诶|你好|您好|hey|hi)(?:(?:假为|甲为|佳为|嘉为|家为|加为)[斯丝思师]?|小位|jav|jv)$/.test(nfRaw)) {
      return { matched: "贾维", remainder: "" };
    }
    const alias = raw.match(
      /^(?:嘿|黑|嗨|哈|海|哎|诶|你好|您好|hey|hi)?[\s,，]*(?:(?:假为|甲为|佳为|嘉为|家为|加为|价为|价位|解为|姐为|姐维|姐喂|解喂|嘉位|佳位|家位|甲位|加位|假位)[斯丝思师]?|甲鱼|贾鱼|驾驭)[\s,，。!！]*(?=请|帮我|帮|打开|关闭|关掉|切换|切到|看看|看下|展开|进入|调出|把|能听|你能|你可以|新建|创建|修改|调整|运行|测试|保存|导出|撤销|停|给我|来个|做个|写个|查一下|检查)/i
    );
    if (alias) return { matched: "贾维", remainder: raw.slice(alias[0].length).trim() };
  }
  const cands: Array<{ nw: string; orig: string }> = [];
  const seen = new Set<string>();
  const add = (nw: string, orig: string) => { if (nw && !seen.has(nw)) { seen.add(nw); cands.push({ nw, orig }); } };
  const addWithPrefixes = (nw: string, orig: string) => {
    add(nw, orig);
    for (const [pfx, alts] of Object.entries(WAKE_PREFIX_HOMOPHONES)) {
      if (nw.startsWith(pfx)) {
        const rest = nw.slice(pfx.length);
        for (const ap of alts) add(ap + rest, orig);
      }
    }
  };
  for (const w of list) {
    const nw = normWakeText(w);
    addWithPrefixes(nw, w);
    for (const [base, homos] of Object.entries(WAKE_HOMOPHONE_MAP)) {
      if (nw.includes(base)) for (const h of homos) addWithPrefixes(nw.replace(base, h), w);
    }
  }
  cands.sort((a, b) => b.nw.length - a.nw.length);
  const cleaned = raw.replace(/^[\s,，。！？!?、]+/, "");
  const nf = normWakeText(cleaned);
  if (!nf) return null;
  for (const { nw, orig } of cands) {
    if (nf === nw) return { matched: orig, remainder: "" };
    const pos = nf.indexOf(nw);
    if (pos < 0 || pos > 2 || (pos > 0 && nf.length > nw.length + 18)) continue;
    // Normalized offsets skip spaces and punctuation, e.g. "Hey Jarvi, Open My File".
    let end = 0, consumed = 0;
    while (end < cleaned.length && consumed < pos + nw.length) {
      consumed += normWakeText(cleaned[end++]).length;
    }
    return { matched: orig, remainder: cleaned.slice(end).replace(/^[\s,，。！？!?、:：]+/, "").trim() };
  }
  return null;
}

export function matchClientSleepWord(text: string): string | null {
  const norm = normWakeText(text);
  if (!norm || norm.length > 14) return null;
  if (SLEEP_EXACT.has(norm)) return norm;
  for (const w of SLEEP_SUFFIXES) {
    if (norm.endsWith(w) && norm.length <= w.length + 4) return w;
  }
  return null;
}

export function playSiriChime(kind: "wake" | "sleep"): void {
  try {
    const AC = window.AudioContext || (window as any).webkitAudioContext;
    if (!AC) return;
    const ctx = new AC();
    const now = ctx.currentTime;
    const notes = kind === "wake" ? [659.25, 987.77] : [880.0, 587.33];
    const peak = kind === "wake" ? 0.13 : 0.09;
    notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + idx * 0.095);
      gain.gain.setValueAtTime(0.0001, now + idx * 0.095);
      gain.gain.exponentialRampToValueAtTime(peak, now + idx * 0.095 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.095 + 0.17);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.095);
      osc.stop(now + idx * 0.095 + 0.19);
    });
    window.setTimeout(() => { try { ctx.close(); } catch {} }, 500);
  } catch {}
}

export function formatMicError(e: any): string {
  const raw = String(e?.message || e || "");
  const name = String(e?.name || "");
  const low = raw.toLowerCase();
  if (low.includes("permission denied by system") || (name === "NotAllowedError" && low.includes("system")))
    return "系统已禁止麦克风访问（请在系统隐私设置中允许 GameCraft 使用麦克风）";
  if (name === "NotAllowedError" || name === "PermissionDeniedError" || low.includes("permission denied"))
    return "麦克风权限被拒绝，请在系统隐私设置中允许应用访问麦克风";
  if (name === "NotFoundError" || name === "DevicesNotFoundError")
    return "未检测到可用麦克风设备，请检查麦克风连接";
  if (name === "NotReadableError" || name === "TrackStartError")
    return "麦克风正被其他程序占用，请关闭占用后重试";
  return raw;
}

export interface WakeCapture {
  ctx: AudioContext;
  stream: MediaStream;
  proc: ScriptProcessorNode;
  pending: Int16Array[];
}
export interface StandbyHandle {
  stop: () => void;
  take: () => WakeCapture | undefined;
}

export async function createStandbyListener(opts: {
  getWakeWords: () => string[];
  localModelReady?: boolean;
  downsample: (f32: Float32Array, sr: number) => Int16Array;
  onLevel: (lvl: number) => void;
  onWake: (remainder: string) => void;
  onError?: (message: string) => void;
}): Promise<StandbyHandle> {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("当前环境不支持麦克风采集");
  const AC = window.AudioContext || (window as any).webkitAudioContext;
  if (!AC) throw new Error("当前环境不支持音频采集");
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
  });
  let alive = true;
  let ctx: AudioContext | undefined;
  let source: MediaStreamAudioSourceNode | undefined;
  let proc: ScriptProcessorNode | undefined;
  let gain: GainNode | undefined;
  let recog: any = null;
  let request: AbortController | undefined;
  let probeTimer: ReturnType<typeof setTimeout> | undefined;
  let queued: Int16Array | undefined;
  let chunks: Int16Array[] = [];
  // Only keep samples *after* the candidate wake clip. Never replay a command
  // already carried by the text remainder, or unrelated pre-wake audio.
  let afterProbe: Int16Array[] = [];
  let afterQueued: Int16Array[] = [];
  function appendTail(tail: Int16Array[], samples: Int16Array) {
    tail.push(samples);
    if (tail.length > Math.ceil(48000 / samples.length)) tail.shift();
  }
  let lastError = "", lastErrorAt = 0;

  function stopRecognition() {
    const rec = recog;
    if (!rec) return;
    recog = null;
    rec.onresult = rec.onend = rec.onerror = null;
    try { rec.abort ? rec.abort() : rec.stop(); } catch {}
  }

  function take(): WakeCapture | undefined {
    if (!alive || !ctx || !proc) return;
    alive = false;
    stopRecognition();
    clearTimeout(probeTimer);
    request?.abort();
    const pending = request ? afterProbe : [];
    queued = undefined;
    chunks = [];
    const rate = ctx.sampleRate;
    proc.onaudioprocess = ev => appendTail(pending, opts.downsample(ev.inputBuffer.getChannelData(0), rate));
    return { ctx, stream, proc, pending };
  }

  function stop() {
    if (!alive) return;
    alive = false;
    stopRecognition();
    clearTimeout(probeTimer);
    request?.abort();
    queued = undefined;
    chunks = [];
    if (proc) proc.onaudioprocess = null;
    for (const node of [source, proc, gain]) {
      try { node?.disconnect(); } catch {}
    }
    for (const track of stream.getTracks()) {
      try { track.stop(); } catch {}
    }
    try { void ctx?.close().catch(() => {}); } catch {}
  }

  function wake(remainder: string) {
    if (!alive) return;
    // The session may take ownership synchronously. Otherwise release everything.
    try { opts.onWake(remainder); } finally { stop(); }
  }

  function report(message: string) {
    const now = performance.now();
    if (!alive || (message === lastError && now - lastErrorAt < 10000)) return;
    lastError = message;
    lastErrorAt = now;
    opts.onError?.(message);
  }

  async function probe(pcm: Int16Array, tail: Int16Array[] = []) {
    // Keep capturing during recognition, with only one pending utterance.
    if (request) { queued = pcm; afterQueued = []; return; }
    afterProbe = tail;
    const controller = request = new AbortController();
    probeTimer = setTimeout(() => {
      controller.abort();
      report("唤醒检测超时");
    }, 12000);
    try {
      const response = await fetch("/api/voice-live/wake-probe", {
        method: "POST",
        headers: getAuthHeaders(),
        body: pcm.buffer as ArrayBuffer,
        signal: controller.signal,
      });
      const data = await response.json();
      if (!alive || controller.signal.aborted) return;
      const error = data?.asrError || data?.error;
      if (!response.ok || data?.ok === false || error || data?.asrReady === false ||
          data?.asrBackend === "local_model_missing" || data?.asrBackend === "none") {
        report(String(error || data?.detail || data?.message ||
          (response.ok ? "本地语音识别未就绪，请检查语音模型" : `唤醒检测失败（HTTP ${response.status}）`)));
      } else if (data?.woke === true) {
        wake(String(data.remainder || "").trim());
      } else if (data?.woke !== false) {
        report("唤醒检测返回了无效结果");
      }
    } catch (e) {
      if (!controller.signal.aborted) report(`唤醒检测失败：${formatMicError(e)}`);
    } finally {
      clearTimeout(probeTimer);
      request = undefined;
      const next = queued;
      queued = undefined;
      if (alive && next) void probe(next, afterQueued);
    }
  }

  try {
    ctx = new AC() as AudioContext;
    if (ctx.state === "suspended" || String(ctx.state) === "interrupted") {
      // WebView can leave resume() pending indefinitely without a user gesture.
      let timer: ReturnType<typeof setTimeout> | undefined;
      try {
        await Promise.race([ctx.resume(), new Promise<never>((_, reject) => {
          timer = setTimeout(() => reject(new Error("音频采集未启动，请点击麦克风重试")), 3000);
        })]);
      } finally { clearTimeout(timer); }
    }
    const rate = ctx.sampleRate;
    source = ctx.createMediaStreamSource(stream);
    proc = ctx.createScriptProcessor(2048, 1, 1);
    gain = ctx.createGain();
    gain.gain.value = 0;

    // Always run local VAD. Some WebViews expose SR but never emit results or errors.
    let speechMs = 0, silenceMs = 0, clipMs = 0, lastEmit = 0, noiseFloor = 0.0012;
    proc.onaudioprocess = (ev) => {
      if (!alive) return;
      const input = ev.inputBuffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
      const rms = Math.sqrt(sum / input.length);
      const now = performance.now();
      if (now - lastEmit >= 180) {
        lastEmit = now;
        opts.onLevel(Math.min(1, rms * 18));
        if (!alive) return;
      }
      const frameMs = input.length / rate * 1000;
      const samples = opts.downsample(input, rate);
      if (request) appendTail(afterProbe, samples);
      if (queued) appendTail(afterQueued, samples);
      chunks.push(samples);
      const startThresh = Math.min(0.0065, Math.max(0.0020, noiseFloor * 2.4));
      const holdThresh = startThresh * 0.72;
      if (speechMs > 0 ? rms >= holdThresh : rms >= startThresh) {
        speechMs += frameMs;
        silenceMs = 0;
      } else if (!speechMs) {
        // Keep a short lead-in for quiet initial consonants.
        noiseFloor = Math.min(0.0045, Math.max(0.0005, noiseFloor * 0.94 + rms * 0.06));
        if (chunks.length > Math.ceil(340 / frameMs)) chunks.shift();
        return;
      } else {
        silenceMs += frameMs;
      }
      clipMs += frameMs;
      if (silenceMs < 380 && clipMs < 6000) return;
      // Flush long speech intact instead of discarding its wake word.
      if (speechMs >= 80) void probe(concatInt16(chunks));
      chunks = [];
      speechMs = silenceMs = clipMs = 0;
    };
    source.connect(proc);
    proc.connect(gain);
    gain.connect(ctx.destination);
  } catch (e) {
    stop();
    throw e;
  }

  // Browser recognition is optional and must not use a remote recognition service.
  const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
  // Prefer the bundled recognizer. Starting two recognizers can split a single
  // wake + command and some embedded browsers expose an unusable native API.
  if (!opts.localModelReady && SR) {
    try {
      const rec = new SR();
      if ("processLocally" in rec) {
        rec.processLocally = true;
        if (rec.processLocally === true) {
          recog = rec;
          rec.lang = "zh-CN";
          rec.continuous = true;
          rec.interimResults = false;
          rec.onresult = (ev: any) => {
            if (!alive || recog !== rec) return;
            const parts: string[] = [];
            for (let i = ev.resultIndex; i < ev.results.length; i++) {
              if (ev.results[i].isFinal === false) break;
              parts.push(ev.results[i][0]?.transcript || "");
            }
            const match = matchClientWakeWord(parts.join(" "), opts.getWakeWords());
            if (match) wake(match.remainder);
          };
          rec.onerror = rec.onend = stopRecognition;
          rec.start();
        }
      }
    } catch { stopRecognition(); }
  }
  return { stop, take };
}
