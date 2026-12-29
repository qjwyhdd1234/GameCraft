function downsampleTo16kInt16(input: Float32Array, srcRate: number): Int16Array {
  if (srcRate === 16000) {
    const out = new Int16Array(input.length);
    for (let i = 0; i < input.length; i++) {
      const s = Math.max(-1, Math.min(1, input[i]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out;
  }
  const ratio = srcRate / 16000;
  const outLen = Math.max(1, Math.floor(input.length / ratio));
  const out = new Int16Array(outLen);
  // Anti-aliased box-averaging downsample prevents high-frequency distortion on "j-/h-" consonants.
  for (let i = 0; i < outLen; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(input.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
    let sum = 0;
    for (let j = start; j < end; j++) sum += input[j];
    const sample = sum / (end - start);
    const s = Math.max(-1, Math.min(1, sample));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

export interface OnboardingMicCallbacks {
  onLevel: (level: number) => void;
  onSpeakingChange: (speaking: boolean) => void;
  onClipReady: (pcm16: Int16Array) => void;
  onError: (msg: string) => void;
}

export interface OnboardingMicHandle {
  pause: () => void;
  resume: () => void;
  stop: () => void;
}

export async function startOnboardingMic(cb: OnboardingMicCallbacks): Promise<OnboardingMicHandle> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error("当前环境不支持麦克风采集");
  }
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
  const ctx = new Ctx();
  if (ctx.state === "suspended" || String(ctx.state) === "interrupted") {
    try { await ctx.resume(); }
    catch (e) {
      stream.getTracks().forEach(t => t.stop());
      void ctx.close();
      throw e;
    }
  }
  const src = ctx.createMediaStreamSource(stream);
  const proc = ctx.createScriptProcessor(2048, 1, 1);

  let paused = false;
  let stopped = false;
  let speaking = false;
  let silenceMs = 0;
  let speechMs = 0;
  let voicedMs = 0;
  let noiseFloor = 0.0012;
  let chunks: Int16Array[] = [];
  let preRoll: Int16Array[] = [];

  const flush = () => {
    if (!chunks.length) return;
    let total = 0;
    for (const c of chunks) total += c.length;
    const merged = new Int16Array(total);
    let off = 0;
    for (const c of chunks) {
      merged.set(c, off);
      off += c.length;
    }
    chunks = [];
    speaking = false;
    silenceMs = 0;
    speechMs = 0;
    cb.onSpeakingChange(false);
    const enough = voicedMs >= 80;
    voicedMs = 0;
    if (enough && merged.length >= 1600) {
      cb.onClipReady(merged);
    }
  };

  proc.onaudioprocess = (ev) => {
    if (stopped || paused) return;
    const input = ev.inputBuffer.getChannelData(0);
    let sum = 0;
    for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
    const rms = Math.sqrt(sum / input.length);
    cb.onLevel(Math.min(1, rms * 16));

    const pcm = downsampleTo16kInt16(input, ctx.sampleRate);
    const frameMs = (input.length / ctx.sampleRate) * 1000;
    const startThresh = Math.min(0.0060, Math.max(0.0018, noiseFloor * 2.4));
    const holdThresh = startThresh * 0.70;

    if (speaking ? rms >= holdThresh : rms >= startThresh) {
      voicedMs += frameMs;
      if (!speaking) {
        speaking = true;
        cb.onSpeakingChange(true);
        chunks = [...preRoll];
        preRoll = [];
      }
      chunks.push(pcm);
      speechMs += frameMs;
      silenceMs = 0;
      if (speechMs >= 4200) flush();
    } else if (speaking) {
      chunks.push(pcm);
      silenceMs += frameMs;
      speechMs += frameMs;
      if (silenceMs >= 360) flush();
    } else {
      noiseFloor = Math.min(0.0042, Math.max(0.0005, noiseFloor * 0.94 + rms * 0.06));
      preRoll.push(pcm);
      if (preRoll.length > Math.ceil(320 / frameMs)) preRoll.shift();
    }
  };

  src.connect(proc);
  const silent = ctx.createGain();
  silent.gain.value = 0;
  proc.connect(silent);
  silent.connect(ctx.destination);

  return {
    pause: () => {
      paused = true;
      voicedMs = speechMs = silenceMs = 0;
      speaking = false;
      chunks = [];
      preRoll = [];
      cb.onSpeakingChange(false);
      cb.onLevel(0);
    },
    resume: () => {
      paused = false;
      speaking = false;
      chunks = [];
      silenceMs = 0;
      speechMs = 0;
    },
    stop: () => {
      stopped = true;
      paused = true;
      proc.onaudioprocess = null;
      try { silent.disconnect(); } catch {}
      try { proc.disconnect(); } catch {}
      try { src.disconnect(); } catch {}
      try { stream.getTracks().forEach((t) => t.stop()); } catch {}
      try { void ctx.close(); } catch {}
    },
  };
}

export function concatInt16(parts: Int16Array[]): Int16Array {
  let total = 0;
  for (const p of parts) total += p.length;
  const out = new Int16Array(total);
  let off = 0;
  for (const p of parts) {
    out.set(p, off);
    off += p.length;
  }
  return out;
}
