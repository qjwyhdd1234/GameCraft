import React, { useEffect, useRef, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  History,
  Pause,
  Play,
  Repeat,
  SlidersHorizontal,
  Undo2,
  Volume2,
} from "lucide-react";
import { api, getAuthHeaders } from "../api";
import {
  QaStatusBadge,
  formatShortTime,
  type Stage2SfxAsset,
} from "./SpriteAssetMetaBar";
import "./Stage2AssetsAudio.css";

interface WaveformResponse {
  ok: boolean;
  path: string;
  durationSec: number;
  sampleRate: number;
  channels: number;
  sampleWidth: number;
  frameCount: number;
  fileSize: number;
  peaks: number[];
}

interface Props {
  projectId: string;
  audioPath: string;
  fileBytes?: number;
  sfxAsset?: Stage2SfxAsset | null;
  onSendPrompt?: (text: string) => void;
}

function formatBytes(bytes?: number): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${bytes} B`;
}

function formatTime(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) return "0:00.0";
  const mins = Math.floor(sec / 60);
  const rem = sec - mins * 60;
  return `${mins}:${rem < 10 ? "0" : ""}${rem.toFixed(1)}`;
}

function formatSampleRate(sr?: number): string {
  if (!sr || sr <= 0) return "";
  if (sr >= 1000) {
    const khz = sr / 1000;
    return `${Number.isInteger(khz) ? khz : khz.toFixed(1)} kHz`;
  }
  return `${sr} Hz`;
}

function formatChannels(ch?: number): string {
  if (!ch || ch <= 0) return "";
  if (ch === 1) return "单声道";
  if (ch === 2) return "立体声";
  return `${ch} 声道`;
}

export const AudioWaveformPreview: React.FC<Props> = ({
  projectId,
  audioPath,
  fileBytes,
  sfxAsset,
  onSendPrompt,
}) => {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const reqSeqRef = useRef(0);

  const ext = audioPath.includes(".") ? `.${audioPath.split(".").pop()}`.toLowerCase() : "";
  const isWav = ext === ".wav";
  const fileName = audioPath.split("/").slice(-1)[0] || audioPath;
  const audioUrl = api.rawFileUrl(audioPath, projectId);

  const [waveform, setWaveform] = useState<WaveformResponse | null>(null);
  const [waveLoading, setWaveLoading] = useState(false);
  const [waveFailed, setWaveFailed] = useState(false);

  const [isPlaying, setIsPlaying] = useState(false);
  const [loop, setLoop] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [mediaDuration, setMediaDuration] = useState(0);
  const [historyOpen, setHistoryOpen] = useState(false);

  useEffect(() => {
    setIsPlaying(false);
    setCurrentTime(0);
    setMediaDuration(0);
    setHistoryOpen(false);
    if (audioRef.current) {
      audioRef.current.currentTime = 0;
    }
  }, [audioPath, projectId]);

  useEffect(() => {
    const seq = ++reqSeqRef.current;
    setWaveform(null);
    setWaveFailed(false);

    if (!isWav || !projectId || !audioPath) {
      setWaveLoading(false);
      return;
    }

    setWaveLoading(true);
    const url = `/api/stage2/sfx/waveform?project_id=${encodeURIComponent(projectId)}&path=${encodeURIComponent(audioPath)}&bars=64`;
    fetch(url, { headers: getAuthHeaders() })
      .then(async (res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = (await res.json()) as WaveformResponse;
        if (reqSeqRef.current !== seq) return;
        if (data && data.ok && Array.isArray(data.peaks) && data.peaks.length > 0) {
          setWaveform(data);
        } else {
          setWaveFailed(true);
        }
      })
      .catch(() => {
        if (reqSeqRef.current !== seq) return;
        setWaveFailed(true);
      })
      .finally(() => {
        if (reqSeqRef.current === seq) setWaveLoading(false);
      });
  }, [projectId, audioPath, isWav]);

  const effectiveDuration =
    (waveform?.durationSec && waveform.durationSec > 0 ? waveform.durationSec : 0) ||
    (Number.isFinite(mediaDuration) && mediaDuration > 0 ? mediaDuration : 0);
  const progress = effectiveDuration > 0 ? Math.min(1, Math.max(0, currentTime / effectiveDuration)) : 0;
  const effectiveSize = waveform?.fileSize ?? fileBytes;
  const peaks = waveform?.peaks || [];

  const seekToRatio = (ratio: number) => {
    const clamped = Math.min(1, Math.max(0, ratio));
    const targetSec = effectiveDuration > 0 ? clamped * effectiveDuration : 0;
    setCurrentTime(targetSec);
    if (audioRef.current) {
      try {
        audioRef.current.currentTime = targetSec;
      } catch {}
    }
  };

  const handleWaveformClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const width = rect.width || 100;
    const ratio = (e.clientX - rect.left) / width;
    seekToRatio(ratio);
  };

  const handleWaveformKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "ArrowRight") {
      e.preventDefault();
      seekToRatio(progress + 0.05);
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      seekToRatio(progress - 0.05);
    }
  };

  const togglePlay = () => {
    const el = audioRef.current;
    if (!el) return;
    if (isPlaying) {
      try {
        el.pause();
      } catch {}
      setIsPlaying(false);
      return;
    }
    try {
      const result = el.play();
      if (result && typeof result.then === "function") {
        result
          .then(() => setIsPlaying(true))
          .catch(() => setIsPlaying(false));
      } else {
        setIsPlaying(true);
      }
    } catch {
      setIsPlaying(false);
    }
  };

  const versions = Array.isArray(sfxAsset?.versions) ? sfxAsset!.versions : [];

  const handleAdjustSfx = () => {
    if (!onSendPrompt || !sfxAsset) return;
    onSendPrompt(
      `请原地调整音效资产「${sfxAsset.title}」（assetId: ${sfxAsset.assetId}，当前版本 v${sfxAsset.revision}，文件：${audioPath}），优化音色、响度与包络细节。`
    );
  };

  const handleRevertSfx = () => {
    if (!onSendPrompt || !sfxAsset) return;
    onSendPrompt(
      `请撤回音效资产「${sfxAsset.title}」（assetId: ${sfxAsset.assetId}，当前版本 v${sfxAsset.revision}，文件：${audioPath}）的最近一次修改，恢复到上一版本。`
    );
  };

  return (
    <div className="stage2-audio-stage" data-testid="audio-waveform-preview">
      {sfxAsset && (
        <div className="stage2-asset-bar" data-testid="sfx-asset-meta-bar">
          <div className="stage2-asset-bar-row">
            <div className="stage2-asset-info">
              <span className="stage2-asset-title" title={sfxAsset.title}>
                {sfxAsset.title}
              </span>
              <span className="stage2-badge is-version" data-testid="sfx-version-badge">
                v{sfxAsset.revision}
              </span>
              <QaStatusBadge qa={sfxAsset.qaSummary} testId="sfx-qa-badge" />
            </div>

            <div className="stage2-asset-actions">
              <button
                type="button"
                className="stage2-action-btn"
                aria-expanded={historyOpen}
                data-testid="sfx-history-toggle"
                onClick={() => setHistoryOpen((v) => !v)}
              >
                <History size={12} />
                版本历史 ({versions.length})
                {historyOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
              </button>

              {onSendPrompt && (
                <>
                  <button
                    type="button"
                    className="stage2-action-btn is-primary"
                    data-testid="sfx-adjust-btn"
                    onClick={handleAdjustSfx}
                  >
                    <SlidersHorizontal size={12} /> 原地调整音效
                  </button>
                  <button
                    type="button"
                    className="stage2-action-btn"
                    data-testid="sfx-revert-btn"
                    onClick={handleRevertSfx}
                  >
                    <Undo2 size={12} /> 撤回上一版
                  </button>
                </>
              )}
            </div>
          </div>

          {historyOpen && (
            <div className="stage2-history-list" data-testid="sfx-history-list">
              {versions.length === 0 ? (
                <div className="stage2-history-item">暂无版本记录</div>
              ) : (
                versions.map((ver) => {
                  const isCurrent = ver.versionId === sfxAsset.versionId || ver.revision === sfxAsset.revision;
                  return (
                    <div
                      key={`${ver.versionId}-${ver.revision}`}
                      className={`stage2-history-item ${isCurrent ? "is-current" : ""}`}
                    >
                      <span className="stage2-history-ver">v{ver.revision}</span>
                      <span className="stage2-history-id">{ver.versionId}</span>
                      <span className="stage2-history-label">{isCurrent ? "当前版本" : "历史快照"}</span>
                      {ver.createdAt && (
                        <span className="stage2-history-time">{formatShortTime(ver.createdAt)}</span>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>
      )}

      <div className="stage2-audio-outer">
        <div className="stage2-audio-card">
          <div className="stage2-audio-head">
            <div className="stage2-audio-title-wrap">
              <div className="stage2-audio-icon">
                <Volume2 size={18} />
              </div>
              <div style={{ minWidth: 0 }}>
                <div className="stage2-audio-filename" data-testid="audio-filename">
                  {fileName}
                </div>
                <div className="stage2-audio-meta-row">
                  {effectiveDuration > 0 && (
                    <span className="stage2-meta-chip" data-testid="audio-duration-meta">
                      {effectiveDuration.toFixed(2)}s
                    </span>
                  )}
                  {waveform?.sampleRate ? (
                    <span className="stage2-meta-chip" data-testid="audio-samplerate-meta">
                      {formatSampleRate(waveform.sampleRate)}
                    </span>
                  ) : null}
                  {waveform?.channels ? (
                    <span className="stage2-meta-chip" data-testid="audio-channels-meta">
                      {formatChannels(waveform.channels)}
                    </span>
                  ) : null}
                  {effectiveSize ? (
                    <span className="stage2-meta-chip" data-testid="audio-size-meta">
                      {formatBytes(effectiveSize)}
                    </span>
                  ) : null}
                </div>
              </div>
            </div>
          </div>

          {isWav && peaks.length > 0 ? (
            <div
              className="stage2-wave-wrap"
              role="slider"
              tabIndex={0}
              aria-label="音频波形进度"
              aria-valuemin={0}
              aria-valuemax={Math.round(effectiveDuration * 100) / 100}
              aria-valuenow={Math.round(currentTime * 100) / 100}
              data-testid="audio-waveform-scrubber"
              onClick={handleWaveformClick}
              onKeyDown={handleWaveformKeyDown}
            >
              <svg
                className="stage2-wave-svg"
                viewBox="0 0 640 88"
                preserveAspectRatio="none"
                data-testid="audio-waveform-svg"
              >
                {peaks.map((peak, idx) => {
                  const total = peaks.length;
                  const slotW = 640 / total;
                  const barW = Math.max(2, slotW * 0.62);
                  const x = idx * slotW + (slotW - barW) / 2;
                  const norm = Math.max(0.05, Math.min(1, Number.isFinite(peak) ? Math.abs(peak) : 0));
                  const barH = Math.max(4, norm * 78);
                  const y = (88 - barH) / 2;
                  const barRatio = total > 1 ? idx / (total - 1) : 0;
                  const played = progress > 0 && barRatio <= progress;
                  return (
                    <rect
                      key={idx}
                      x={x}
                      y={y}
                      width={barW}
                      height={barH}
                      rx={barW / 2}
                      className={`stage2-wave-bar ${played ? "is-played" : ""}`}
                      data-testid="audio-waveform-bar"
                      data-played={played ? "true" : "false"}
                    />
                  );
                })}
                <line
                  className="stage2-wave-playhead"
                  x1={progress * 640}
                  x2={progress * 640}
                  y1={2}
                  y2={86}
                />
              </svg>
            </div>
          ) : (
            <div className="stage2-wave-fallback" data-testid="audio-waveform-fallback">
              <span>
                {!isWav
                  ? `当前格式 (${ext || "audio"}) 使用原生播放器试听`
                  : waveLoading
                  ? "正在提取 PCM 波形峰值…"
                  : waveFailed
                  ? "波形暂不可用，已切换原生播放器试听"
                  : "准备就绪"}
              </span>
            </div>
          )}

          <div className="stage2-audio-controls">
            <button
              type="button"
              className="stage2-play-btn"
              data-testid="audio-play-toggle"
              onClick={togglePlay}
            >
              {isPlaying ? <Pause size={14} /> : <Play size={14} />}
              {isPlaying ? "暂停" : "播放"}
            </button>

            <button
              type="button"
              className={`stage2-action-btn ${loop ? "is-active" : ""}`}
              aria-pressed={loop}
              data-testid="audio-loop-toggle"
              onClick={() => setLoop((v) => !v)}
            >
              <Repeat size={12} /> 循环
            </button>

            <span className="stage2-time-readout" data-testid="audio-time-readout">
              {formatTime(currentTime)} / {formatTime(effectiveDuration)}
            </span>
          </div>

          <audio
            ref={audioRef}
            className="stage2-native-audio"
            controls
            preload="metadata"
            src={audioUrl}
            loop={loop}
            data-testid="audio-native-element"
            onLoadedMetadata={(e) => {
              const dur = e.currentTarget.duration;
              if (Number.isFinite(dur) && dur > 0) setMediaDuration(dur);
            }}
            onTimeUpdate={(e) => {
              setCurrentTime(e.currentTarget.currentTime || 0);
            }}
            onPlay={() => setIsPlaying(true)}
            onPause={() => setIsPlaying(false)}
            onEnded={() => setIsPlaying(false)}
          />
        </div>
      </div>
    </div>
  );
};
