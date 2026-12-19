export type WakePresetId = "jarvi" | "steve" | "gamecraft";
export const WAKE_WORD_PRESETS: Record<WakePresetId, { label: string; short: string; words: string[] }> = {
  jarvi: { label: "贾维 · Jarvi", short: "贾维 / Jarvi", words: ["贾维", "嘿贾维", "你好贾维", "Jarvi", "Hey Jarvi", "Hi Jarvi"] },
  steve: { label: "史蒂夫 · Steve", short: "史蒂夫 / Steve", words: ["史蒂夫", "嘿史蒂夫", "你好史蒂夫", "Steve", "Hey Steve", "Hi Steve"] },
  gamecraft: { label: "GameCraft", short: "GameCraft", words: ["GameCraft", "嘿GameCraft", "Hey GameCraft", "Hi GameCraft", "Game Craft"] },
};
export const DEFAULT_WAKE_WORDS = WAKE_WORD_PRESETS.jarvi.words;
const WAKE_HOMOPHONE_MAP: Record<string, string[]> = {
  "贾维": ["佳维", "家维", "嘉维", "加维", "甲维", "假维", "贾威", "贾伟", "贾卫", "贾唯", "贾微", "贾为"],
  "jarvi": ["jarvy", "jarvee", "jarvie", "javi", "jarvis"],
  "史蒂夫": ["斯蒂夫", "史提夫", "施蒂夫", "史地夫", "世蒂夫", "师蒂夫", "史蒂芙", "斯蒂芙"],
  "steve": ["steev", "steeve"],
};
const SLEEP_EXACT = new Set(["停", "停下", "停一下", "停止", "停吧", "停下来", "快停", "快停下", "先停", "先停下", "先停一下", "别说了", "别讲了", "别做了", "别弄了", "别动了", "先别说了", "可以停了", "打住", "住手", "住口", "暂停", "暂停一下", "取消", "算了", "闭嘴", "闭麦", "关麦", "好了", "好了好了", "行了", "行了行了", "可以了", "够了", "退下", "退下吧", "下去吧", "拜拜", "再见", "休息", "休息吧", "先休息", "先这样", "先这样吧", "就这样", "就这样吧", "不用了", "不需要了", "没事了", "没别的事了", "回去吧", "待机", "回待机", "休眠", "关闭语音", "关掉语音", "停止聆听", "停止监听", "结束对话", "结束语音", "晚安", "stop", "stopit", "stopnow", "stoplistening", "halt", "pause", "cancel", "abort", "quit", "exit", "shutup", "quiet", "silence", "enough", "thatsenough", "alldone", "done", "nevermind", "nvm", "dismiss", "standby", "sleep", "gotosleep", "rest", "bye", "byebye", "goodbye", "seeya", "goodnight"]);
const SLEEP_SUFFIXES: string[] = ["停下", "停一下", "停止", "停吧", "停下来", "别说了", "别讲了", "别做了", "打住", "住手", "暂停", "取消", "算了", "闭嘴", "闭麦", "关麦", "退下", "拜拜", "再见", "休息吧", "先这样", "关闭语音", "关掉语音", "停止聆听", "停止监听", "结束对话", "不用了", "没事了", "回去吧", "回待机", "休眠", "stop", "stopnow", "stoplistening", "cancel", "pause", "sleep", "standby", "dismiss", "bye", "goodbye", "nevermind"];

export function normWakeText(t: string): string {
  return (t || "").trim().toLowerCase().replace(/[\s,，。！？!?、;；:："'“”‘’\-_.~～]+/g, "");
}

export function matchClientWakeWord(text: string, wakeWords?: string[]): { matched: string; remainder: string } | null {
  const raw = (text || "").trim();
  if (!raw) return null;
  const list = (wakeWords && wakeWords.length ? wakeWords : DEFAULT_WAKE_WORDS).map((w) => w.trim()).filter(Boolean);
  const cands: Array<{ nw: string; orig: string }> = [];
  const seen = new Set<string>();
  const add = (nw: string, orig: string) => { if (nw && !seen.has(nw)) { seen.add(nw); cands.push({ nw, orig }); } };
  for (const w of list) {
    const nw = normWakeText(w);
    add(nw, w);
    for (const [base, homos] of Object.entries(WAKE_HOMOPHONE_MAP)) {
      if (nw.includes(base)) for (const h of homos) add(nw.replace(base, h), w);
    }
  }
  cands.sort((a, b) => b.nw.length - a.nw.length);
  const cleaned = raw.replace(/^[\s,，。！？!?、]+/, "");
  const nf = normWakeText(cleaned);
  if (!nf) return null;
  for (const { nw, orig } of cands) {
    if (nf === nw) return { matched: orig, remainder: "" };
    if (nf.startsWith(nw)) {
      const idx = cleaned.toLowerCase().indexOf(nw.slice(0, Math.min(2, nw.length)));
      const rem = idx >= 0 ? cleaned.slice(idx + nw.length).replace(/^[\s,，。！？!?、:：]+/, "").trim() : nf.slice(nw.length);
      return { matched: orig, remainder: rem };
    }
    const pos = nf.indexOf(nw);
    if (pos > 0 && pos <= 2 && nf.length <= nw.length + 18) return { matched: orig, remainder: nf.slice(pos + nw.length).trim() };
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
    return "系统已禁止麦克风访问（请在 Windows 设置 → 隐私和安全性 → 麦克风中开启）";
  if (name === "NotAllowedError" || name === "PermissionDeniedError" || low.includes("permission denied"))
    return "麦克风权限被拒绝，请在系统隐私设置中允许应用访问麦克风";
  if (name === "NotFoundError" || name === "DevicesNotFoundError")
    return "未检测到可用麦克风设备，请检查麦克风连接";
  if (name === "NotReadableError" || name === "TrackStartError")
    return "麦克风正被其他程序占用，请关闭占用后重试";
  return raw;
}

export interface StandbyHandle { stop: () => void; }

export async function createStandbyListener(opts: {
  getWakeWords: () => string[];
  downsample: (f32: Float32Array, sr: number) => Int16Array;
  onLevel: (lvl: number) => void;
  onWake: (remainder: string) => void;
}): Promise<StandbyHandle> {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("当前环境不支持麦克风采集");
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
  });
  let alive = true;
  let useVadProbe = false;
  let recog: any = null;
  const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
  if (SR) {
    const launchSR = () => {
      if (!alive) return;
      try {
        const rec = new SR();
        rec.lang = "zh-CN"; rec.continuous = true; rec.interimResults = true;
        rec.onresult = (ev: any) => {
          if (!alive) return;
          for (let i = ev.resultIndex; i < ev.results.length; i++) {
            const txt = String(ev.results[i]?.[0]?.transcript || "").trim();
            const wm = matchClientWakeWord(txt, opts.getWakeWords());
            if (wm) { alive = false; opts.onWake(wm.remainder); return; }
          }
        };
        rec.onerror = (ev: any) => {
          const err = String(ev?.error || "");
          if (err === "network" || err === "service-not-allowed" || err === "not-allowed") useVadProbe = true;
        };
        rec.onend = () => { if (alive && !useVadProbe) setTimeout(launchSR, 350); };
        recog = rec; rec.start();
      } catch { useVadProbe = true; }
    };
    launchSR();
  } else { useVadProbe = true; }

  const ctx = new AudioContext();
  const srcNode = ctx.createMediaStreamSource(stream);
  const proc = ctx.createScriptProcessor(4096, 1, 1);
  let chunks: Int16Array[] = []; let speechMs = 0, silMs = 0, probing = false, lastEmit = 0;
  proc.onaudioprocess = (ev) => {
    if (!alive) return;
    const f32 = ev.inputBuffer.getChannelData(0);
    let sum = 0; for (let i = 0; i < f32.length; i++) sum += f32[i] * f32[i];
    const rms = Math.sqrt(sum / f32.length);
    const now = performance.now();
    if (now - lastEmit > 180) { lastEmit = now; opts.onLevel(Math.min(1, rms * 5)); }
    if (!useVadProbe || probing) return;
    const frameMs = (f32.length / ctx.sampleRate) * 1000;
    if (rms > 0.022) {
      speechMs += frameMs; silMs = 0; chunks.push(opts.downsample(f32, ctx.sampleRate));
      if (speechMs > 2800) { chunks = chunks.slice(-16); speechMs = 1500; }
    } else if (speechMs > 0) {
      silMs += frameMs; chunks.push(opts.downsample(f32, ctx.sampleRate));
      if (silMs >= 520) {
        const totalLen = chunks.reduce((a, b) => a + b.length, 0); const capMs = speechMs;
        const merged = new Int16Array(totalLen); let off = 0;
        for (const c of chunks) { merged.set(c, off); off += c.length; }
        chunks = []; speechMs = 0; silMs = 0;
        if (capMs >= 320 && totalLen >= 2400) {
          probing = true;
          fetch("/api/voice-live/wake-probe", { method: "POST", body: merged.buffer })
            .then((r) => r.json()).then((d) => { if (alive && d?.woke) { alive = false; opts.onWake(d.remainder || ""); } })
            .catch(() => {}).finally(() => { probing = false; });
        }
      }
    }
  };
  const gain = ctx.createGain(); gain.gain.value = 0;
  srcNode.connect(proc); proc.connect(gain); gain.connect(ctx.destination);
  return {
    stop: () => {
      alive = false;
      try { recog?.stop(); } catch {}
      try { proc.disconnect(); } catch {}
      try { ctx.close(); } catch {}
      stream.getTracks().forEach((t) => { try { t.stop(); } catch {} });
    },
  };
}
