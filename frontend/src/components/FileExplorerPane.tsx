import React, { useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  AtSign,
  Box,
  Check,
  Copy,
  Crosshair,
  FileCode2,
  FileImage,
  FileText,
  Folder,
  Loader2,
  RefreshCw,
  Scissors,
  Volume2,
} from "lucide-react";
import { api, getAuthHeaders } from "../api";
import { setActiveDragItem, startNativeCanvasDrag } from "../dragBridge";
import type { FileReadResult, WorkspaceFile } from "../types";
import { parentDirOf } from "../utils/spritePreview";
import { AudioWaveformPreview } from "./AudioWaveformPreview";
import { ImagePreviewStage } from "./ImagePreviewStage";
import {
  SpriteAssetMetaBar,
  matchSfxAsset,
  matchSpriteAsset,
  type Stage2AssetsResponse,
  type Stage2SfxAsset,
  type Stage2SpriteAsset,
} from "./SpriteAssetMetaBar";
import { SpritePostProcessModal } from "./SpritePostProcessModal";

interface Props {
  projectId: string;
  initialFilePath?: string | null;
  onMentionFile: (relPath: string) => void;
  onImportImage: (relPath: string, name: string) => void;
  onOpenModelPath: (relPath: string) => void;
  onToast: (msg: string) => void;
  onSendPrompt?: (text: string) => void;
}

const IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".webp", ".gif"]);
const AUDIO_EXTS = new Set([".wav", ".mp3", ".ogg"]);
const TEXT_EXTS = new Set([
  ".luau",
  ".lua",
  ".py",
  ".ts",
  ".tsx",
  ".js",
  ".jsx",
  ".json",
  ".md",
  ".txt",
  ".toml",
  ".yaml",
  ".yml",
  ".css",
  ".html",
  ".xml",
  ".cfg",
  ".ini",
  ".ps1",
  ".cmd",
  ".sh",
]);

export const FileExplorerPane: React.FC<Props> = ({
  projectId,
  initialFilePath,
  onMentionFile,
  onImportImage,
  onOpenModelPath,
  onToast,
  onSendPrompt,
}) => {
  const [cwd, setCwd] = useState(".");
  const [items, setItems] = useState<WorkspaceFile[]>([]);
  const [filter, setFilter] = useState("");
  const [loadingDir, setLoadingDir] = useState(false);
  const [stage2Sprites, setStage2Sprites] = useState<Stage2SpriteAsset[]>([]);
  const [stage2Sfx, setStage2Sfx] = useState<Stage2SfxAsset[]>([]);

  const [selectedPath, setSelectedPath] = useState("");
  const [selectedKind, setSelectedKind] = useState<"none" | "text" | "image" | "glb" | "audio" | "binary">("none");
  const [fileData, setFileData] = useState<FileReadResult | null>(null);
  const [loadingFile, setLoadingFile] = useState(false);
  const [copied, setCopied] = useState(false);
  const [showSpriteProcess, setShowSpriteProcess] = useState(false);
  const dirSeqRef = useRef(0);
  const fileSeqRef = useRef(0);
  const assetsSeqRef = useRef(0);

  const loadStage2Assets = async (pid: string) => {
    if (!pid) {
      setStage2Sprites([]);
      setStage2Sfx([]);
      return;
    }
    const seq = ++assetsSeqRef.current;
    try {
      const res = await fetch(`/api/stage2/assets?project_id=${encodeURIComponent(pid)}`, {
        headers: getAuthHeaders(),
      });
      if (!res.ok) return;
      const data = (await res.json()) as Partial<Stage2AssetsResponse>;
      if (assetsSeqRef.current !== seq) return;
      setStage2Sprites(Array.isArray(data?.sprites) ? data.sprites : []);
      setStage2Sfx(Array.isArray(data?.sfx) ? data.sfx : []);
    } catch {
      // Stage 2 assets metadata is optional; never block file browsing.
    }
  };

  const loadDir = async (dirPath: string) => {
    if (!projectId) return;
    const seq = ++dirSeqRef.current;
    setLoadingDir(true);
    try {
      const res = await api.listFiles(dirPath, projectId);
      if (dirSeqRef.current !== seq) return;
      setCwd(res.cwd);
      setItems(res.items || []);
    } finally {
      if (dirSeqRef.current === seq) setLoadingDir(false);
    }
  };

  const openFile = async (relPath: string, extHint?: string) => {
    const ext = (extHint ?? (relPath.includes(".") ? `.${relPath.split(".").pop()}` : "")).toLowerCase();
    const seq = ++fileSeqRef.current;
    setSelectedPath(relPath);
    setFileData(null);
    setShowSpriteProcess(false);

    if (IMAGE_EXTS.has(ext)) {
      setSelectedKind("image");
      setLoadingFile(false);
      return;
    }
    if (AUDIO_EXTS.has(ext)) {
      setSelectedKind("audio");
      setLoadingFile(false);
      return;
    }
    if (ext === ".glb") {
      setSelectedKind("glb");
      setLoadingFile(false);
      return;
    }
    if (!TEXT_EXTS.has(ext) && ext !== "") {
      setSelectedKind("binary");
      setLoadingFile(false);
      return;
    }

    setSelectedKind("text");
    setLoadingFile(true);
    try {
      const res = await api.readFile(relPath, projectId);
      if (fileSeqRef.current !== seq) return;
      setFileData(res);
    } catch (e: any) {
      if (fileSeqRef.current === seq) onToast(`读取文件失败：${e?.message || String(e)}`);
    } finally {
      if (fileSeqRef.current === seq) setLoadingFile(false);
    }
  };

  useEffect(() => {
    dirSeqRef.current += 1;
    fileSeqRef.current += 1;
    assetsSeqRef.current += 1;
    setSelectedPath("");
    setSelectedKind("none");
    setFileData(null);
    setShowSpriteProcess(false);
    setStage2Sprites([]);
    setStage2Sfx([]);
    loadDir(".");
    void loadStage2Assets(projectId);
  }, [projectId]);

  useEffect(() => {
    if (!initialFilePath || !projectId) return;
    const parent = initialFilePath.includes("/") ? initialFilePath.split("/").slice(0, -1).join("/") : ".";
    loadDir(parent || ".");
    openFile(initialFilePath);
  }, [initialFilePath, projectId]);

  const filteredItems = items.filter((it) => it.name.toLowerCase().includes(filter.trim().toLowerCase()));
  const lines = fileData ? fileData.content.split(/\r?\n/) : [];
  const fileName = selectedPath.split("/").slice(-1)[0] || "";
  const selectedItem = items.find((it) => it.path === selectedPath);
  const matchedSprite = selectedKind === "image" ? matchSpriteAsset(stage2Sprites, selectedPath) : null;
  const matchedSfx = selectedKind === "audio" ? matchSfxAsset(stage2Sfx, selectedPath) : null;

  return (
    <div className="files-ide">
      <div className="files-tree-col">
        <div className="files-tree-head">
          <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
            <button
              className="btn btn-sm btn-icon"
              disabled={cwd === "."}
              title="返回上一级目录"
              onClick={() => {
                const parent = cwd.includes("/") ? cwd.split("/").slice(0, -1).join("/") : ".";
                loadDir(parent || ".");
              }}
            >
              <ArrowLeft size={12} />
            </button>
            <span
              className="mono"
              style={{ flex: 1, fontSize: 11, color: "var(--ink-2)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
              title={cwd}
            >
              {cwd}
            </span>
            <button
              className="btn btn-ghost btn-icon sm"
              onClick={() => {
                loadDir(cwd);
                void loadStage2Assets(projectId);
              }}
              title="刷新目录"
            >
              <RefreshCw size={12} className={loadingDir ? "spin" : ""} />
            </button>
          </div>
          <input
            className="input"
            style={{ height: 26, fontSize: 11.5 }}
            placeholder="过滤当前目录…"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        </div>

        <div className="files-tree-list">
          {filteredItems.map((f) => {
            const active = selectedPath === f.path;
            return (
              <div
                key={f.path}
                className={`file-row ${active ? "active" : ""}`}
                draggable={!f.isDir}
                onDragStart={(e) => {
                  if (f.isDir) return;
                  startNativeCanvasDrag(e, {
                    path: f.path,
                    name: f.name,
                    kind: IMAGE_EXTS.has(f.ext) ? "image" : f.ext === ".glb" ? "model" : "file",
                    projectId,
                    previewUrl: IMAGE_EXTS.has(f.ext) ? api.thumbUrl(f.path, projectId, 240) : undefined,
                  });
                }}
                onDragEnd={() => setActiveDragItem(null)}
                title={f.isDir ? f.path : `${f.path} · 点击预览，拖入左侧对话框即可引用`}
                onClick={() => {
                  if (f.isDir) {
                    setFilter("");
                    loadDir(f.path);
                  } else {
                    openFile(f.path, f.ext);
                  }
                }}
              >
                {f.isDir ? (
                  <Folder size={13} color="var(--amber)" style={{ flexShrink: 0 }} />
                ) : f.ext === ".glb" ? (
                  <Box size={13} color="var(--cyan)" style={{ flexShrink: 0 }} />
                ) : IMAGE_EXTS.has(f.ext) ? (
                  <FileImage size={13} color="var(--purple)" style={{ flexShrink: 0 }} />
                ) : AUDIO_EXTS.has(f.ext) ? (
                  <Volume2 size={13} color="var(--green)" style={{ flexShrink: 0 }} />
                ) : TEXT_EXTS.has(f.ext) ? (
                  <FileCode2 size={13} color="var(--accent)" style={{ flexShrink: 0 }} />
                ) : (
                  <FileText size={13} color="var(--ink-3)" style={{ flexShrink: 0 }} />
                )}
                <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {f.name}
                </span>
                {!f.isDir && (
                  <span className="mono" style={{ fontSize: 10, color: "var(--ink-3)" }}>
                    {f.bytes > 1024 ? `${(f.bytes / 1024).toFixed(0)}K` : `${f.bytes}B`}
                  </span>
                )}
              </div>
            );
          })}
        </div>
      </div>

      <div className="code-reader-col">
        {selectedKind === "none" ? (
          <div className="empty-state">
            <FileCode2 size={28} color="var(--accent)" strokeWidth={1.5} />
            <div style={{ color: "var(--ink)", fontWeight: 600, fontSize: 13 }}>项目代码与资产阅读器</div>
            <div style={{ fontSize: 12, maxWidth: 340, lineHeight: 1.6 }}>
              在左侧点选任意 `.luau` / `.py` / `.json` / `.md` 直接阅读并一键 `@ 引用` 到对话，点图片可导入实机点选视口，点 `.glb` 可直接打开 3D 拆件。
            </div>
          </div>
        ) : (
          <>
            <div className="code-reader-head">
              <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
                <span className="mono" style={{ fontSize: 12, color: "var(--ink)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {selectedPath}
                </span>
                {fileData && (
                  <span className="mono" style={{ fontSize: 10.5, color: "var(--ink-3)", flexShrink: 0 }}>
                    {fileData.lines} 行 · {(fileData.bytes / 1024).toFixed(1)} KB
                  </span>
                )}
              </div>

              <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                {selectedKind === "text" && fileData && (
                  <>
                    <button
                      className="btn btn-sm"
                      onClick={() => {
                        navigator.clipboard?.writeText(fileData.content).catch(() => {});
                        setCopied(true);
                        setTimeout(() => setCopied(false), 1400);
                      }}
                    >
                      {copied ? <Check size={12} color="var(--green)" /> : <Copy size={12} />}
                      {copied ? "已复制" : "复制"}
                    </button>
                    <button
                      className="btn btn-primary btn-sm"
                      onClick={() => {
                        onMentionFile(selectedPath);
                        onToast(`已将 @${fileName} 挂载到对话输入框`);
                      }}
                    >
                      <AtSign size={12} /> 引用到对话
                    </button>
                  </>
                )}

                {selectedKind === "image" && (
                  <>
                    <button
                      type="button"
                      className={`btn btn-sm${showSpriteProcess ? " active" : ""}`}
                      data-testid="sprite-post-process-toggle"
                      aria-expanded={showSpriteProcess}
                      onClick={() => setShowSpriteProcess((v) => !v)}
                    >
                      <Scissors size={12} /> 去背 / 切帧打包
                    </button>
                    <button
                      className="btn btn-primary btn-sm"
                      onClick={() => onImportImage(selectedPath, fileName)}
                    >
                      <Crosshair size={12} /> 导入到实机点选视口
                    </button>
                  </>
                )}

                {selectedKind === "glb" && (
                  <button
                    className="btn btn-primary btn-sm"
                    onClick={() => onOpenModelPath(selectedPath)}
                  >
                    <Box size={12} /> 在 3D 拆件视口打开
                  </button>
                )}
              </div>
            </div>

            {selectedKind === "text" && (
              <div className="code-reader-body">
                {loadingFile ? (
                  <div className="empty-state">
                    <Loader2 size={18} className="spin" /> 正在加载文件内容…
                  </div>
                ) : (
                  <>
                    {lines.map((ln, idx) => (
                      <div key={idx} className="code-line">
                        <span className="code-ln">{idx + 1}</span>
                        <span className="code-txt">{ln || " "}</span>
                      </div>
                    ))}
                    {fileData?.truncated && (
                      <div style={{ padding: "10px 16px", color: "var(--amber)", fontSize: 11.5 }}>
                        文件超过 220KB，已截断预览尾部内容。
                      </div>
                    )}
                  </>
                )}
              </div>
            )}

            {selectedKind === "image" && (
              <>
                {matchedSprite && (
                  <SpriteAssetMetaBar
                    asset={matchedSprite}
                    filePath={selectedPath}
                    onSendPrompt={onSendPrompt}
                  />
                )}
                {showSpriteProcess && (
                  <SpritePostProcessModal
                    projectId={projectId}
                    sourcePath={selectedPath}
                    onClose={() => setShowSpriteProcess(false)}
                    onProcessed={() => {
                      void loadDir(cwd);
                      void loadStage2Assets(projectId);
                    }}
                    onOpenResultPath={(relPath) => {
                      const targetDir = parentDirOf(relPath);
                      if (targetDir && targetDir !== cwd) {
                        void loadDir(targetDir);
                      }
                      void openFile(relPath);
                    }}
                    onToast={onToast}
                  />
                )}
                <ImagePreviewStage
                  imagePath={selectedPath}
                  imageUrl={api.rawFileUrl(selectedPath, projectId)}
                  projectId={projectId}
                  alt={fileName}
                  siblingFiles={
                    !loadingDir && cwd === parentDirOf(selectedPath)
                      ? items.filter((it) => !it.isDir).map((it) => it.name)
                      : undefined
                  }
                />
              </>
            )}

            {selectedKind === "audio" && (
              <AudioWaveformPreview
                projectId={projectId}
                audioPath={selectedPath}
                fileBytes={selectedItem?.bytes}
                sfxAsset={matchedSfx}
                onSendPrompt={onSendPrompt}
              />
            )}

            {selectedKind === "glb" && (
              <div className="empty-state">
                <Box size={32} color="var(--cyan)" />
                <div style={{ color: "var(--ink)", fontWeight: 600 }}>{fileName}</div>
                <div style={{ fontSize: 12 }}>点击右上角「在 3D 拆件视口打开」即可旋转模型并精确点击子网格。</div>
              </div>
            )}

            {selectedKind === "binary" && (
              <div className="empty-state">
                <FileText size={28} />
                <div style={{ color: "var(--ink)", fontWeight: 600 }}>{fileName}</div>
                <div style={{ fontSize: 12 }}>该格式为二进制文件，暂不支持文本直读。</div>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
};
