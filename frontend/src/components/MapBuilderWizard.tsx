import React, { useEffect, useRef, useState } from "react";
import { useDialogFocusTrap } from "../hooks/useDialogFocusTrap";
import { Camera, CheckCircle2, Compass, Layers, Lock, Palette, Sparkles, Trees, Wand2, X } from "lucide-react";
import type { MapDirectorState } from "../types";

interface Props {
  director: MapDirectorState | null;
  hasActiveSnapshot: boolean;
  onRunStage: (stageIdx: number, prompt: string, withCompareSheet?: boolean) => void;
  onLockCamera: () => void;
  onPickReferenceFromDesign: () => void;
  onClose: () => void;
}

const STAGES: Array<{
  step: number;
  title: string;
  sub: string;
  icon: React.ReactNode;
  compareSheet?: boolean;
  buildPrompt: (dir: MapDirectorState | null) => string;
}> = [
  {
    step: 1,
    title: "① 氛围光影与主色调校准",
    sub: "按效果图主色板重调 Lighting、Atmosphere、Bloom、ColorCorrection 与地形 Grass/Rock/Sand 色彩，立刻告别灰暗塑料感",
    icon: <Palette size={15} color="#38bdf8" />,
    buildPrompt: (dir) =>
      `【效果图建图 · 第1步：氛围与配色校准】请先仔细观察当前锁定的目标效果图（${dir?.referenceTitle || "目标效果图"}）与实测主色板（天空 ${dir?.referencePalette?.skyAvgHex || "见参考图"}，地面 ${dir?.referencePalette?.groundAvgHex || "见参考图"}）。` +
      `用 ChangeHistoryService 包装，在 Roblox Studio 中精细调校 Lighting（Future 光照、ClockTime、Brightness、Ambient/OutdoorAmbient、ColorShift_Top）、Atmosphere（Density/Offset/Color/Decay/Glare/Haze）、ColorCorrectionEffect、SunRaysEffect、BloomEffect，以及 Terrain:SetMaterialColor（Grass/LeafyGrass/Rock/Sand/Ground）。不要删改现有建筑，调完后用对齐机位（preset=reference_match）抓图并保存。`,
  },
  {
    step: 2,
    title: "② 宏观地形高低与路径轮廓",
    sub: "对照效果图雕琢山坡起伏、台地层次、自然蜿蜒小路与水岸轮廓，杜绝死板大平地",
    icon: <Compass size={15} color="#4ade80" />,
    buildPrompt: (dir) =>
      `【效果图建图 · 第2步：宏观地形与路径轮廓】对照目标效果图（${dir?.referenceTitle || "目标效果图"}）的远中近景山体剪影与路径构图，在不破坏已完成建筑和核心板块的前提下，优化 Roblox Terrain 地形起伏、坡度过渡、道路蜿蜒感与水岸层次，保证与锁定对比机位的画面构成高度一致。完成后执行 studio_audit_scene 检查有无建筑因地形变动悬空，再用 preset=reference_match 截屏并保存。`,
  },
  {
    step: 3,
    title: "③ 主体建筑与地标精准落位",
    sub: "优先复用项目 assets/ 与 ServerStorage 精致 3D 模型替换廉价灰方块，全部射线贴地防穿模",
    icon: <Layers size={15} color="#818cf8" />,
    buildPrompt: (dir) =>
      `【效果图建图 · 第3步：地标建筑落位与去白模】先调用 studio_audit_scene 找出当前场景中的灰色白模或悬空建筑；对照目标效果图（${dir?.referenceTitle || "目标效果图"}）的位置与比例，优先复用项目 assets/ 或 ServerStorage 中已有精致 3D 模型（必要时用 Forma/Blender 补件），所有放置对象必须用 Workspace:Raycast 贴地并下沉 0.2 stud，检查间距防穿模。完成后用 preset=reference_match 截屏并保存。`,
  },
  {
    step: 4,
    title: "④ 分层梦幻草地、植被与前景装点",
    sub: "铺设基底草 + 板块差异装饰草 + 三级尺寸树冠 + 崖石花木与前景视觉框架",
    icon: <Trees size={15} color="#34d399" />,
    buildPrompt: (dir) =>
      `【效果图建图 · 第4步：分层植被与画面精致度提升】对照目标效果图（${dir?.referenceTitle || "目标效果图"}）的植被密度、色彩渐变与前景构图，用射线贴地方式铺设柔和梦幻基底草与差异化装饰草簇、大中小三级尺度树木与花石点缀，特别补强镜头前景左右视觉引导与地标周边融合度，绝不遮挡相机镜头。完成后用 preset=reference_match 截屏并保存。`,
  },
  {
    step: 5,
    title: "⑤ 效果图并排对照体检 & 自动精修",
    sub: "自动生成「左效果图｜右同机位实机」对照图 + 全图防悬空体检，直击 Top 3 落差项并逐个修到接近效果图",
    icon: <Wand2 size={15} color="#f43f5e" />,
    compareSheet: true,
    buildPrompt: (dir) =>
      `【效果图建图 · 第5步：并排视觉验收与精准精修】请仔细对比刚生成的「左：目标效果图（${dir?.referenceTitle || ""}）｜ 右：当前同机位实机」并排对比图，并先执行 studio_audit_scene 体检。请严格列出当前实机与效果图差距最大的前 3 项（如配色偏差、地形剪影、植被密度、建筑体量、悬空/穿模），逐项在 Roblox Studio 中精准修复（不动未出问题的已完成区域），修完后重新用 preset=reference_match 抓图并保存。`,
  },
];

export const MapBuilderWizard: React.FC<Props> = ({
  director,
  hasActiveSnapshot,
  onRunStage,
  onLockCamera,
  onPickReferenceFromDesign,
  onClose,
}) => {
  const hasRef = Boolean(director?.referenceImagePath);
  const hasCam = Boolean(director?.referenceCamera);
  const pal = director?.referencePalette;
  const [closing, setClosing] = useState(false);
  const closeTimerRef = useRef<number | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const requestClose = () => {
    if (closeTimerRef.current !== null) return;
    setClosing(true);
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      onCloseRef.current();
    }, 255);
  };

  useEffect(
    () => () => {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
        closeTimerRef.current = null;
      }
    },
    []
  );

  const dialogRef = useRef<HTMLDivElement | null>(null);
  useDialogFocusTrap(dialogRef, true, requestClose);

  return (
    <div className={`modal-backdrop ${closing ? "closing" : ""}`} onClick={requestClose}>
      <div
        ref={dialogRef}
        className="modal-card"
        role="dialog"
        aria-modal="true"
        aria-label="效果图对照建图向导"
        tabIndex={-1}
        style={{ width: 660 }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Sparkles size={15} color="var(--accent)" />
            <span style={{ fontWeight: 650, fontSize: 14 }}>效果图对照建图向导（5 步闭环精修）</span>
          </div>
          <button className="btn btn-ghost btn-icon sm" onClick={requestClose}>
            <X size={15} />
          </button>
        </div>

        {/* Target Reference & Camera Lock Card */}
        <div className="setting-row" style={{ alignItems: "flex-start", gap: 12 }}>
          {hasRef && director?.referenceUrl ? (
            <img
              src={director.referenceUrl}
              alt={director.referenceTitle}
              style={{ width: 132, height: 84, objectFit: "cover", borderRadius: 6, border: "1px solid var(--border-strong)", flexShrink: 0 }}
            />
          ) : (
            <div style={{ width: 132, height: 84, borderRadius: 6, border: "1px dashed var(--border-strong)", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 11, color: "var(--ink-3)", flexShrink: 0 }}>
              未选效果图
            </div>
          )}

          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 3 }}>
              {hasRef ? `目标效果图：${director?.referenceTitle}` : "第 0 步：先选一张效果图设为目标"}
            </div>
            <div style={{ fontSize: 11, color: "var(--ink-3)", marginBottom: 7 }}>
              {hasCam ? (
                <span style={{ color: "var(--green)" }}>
                  <CheckCircle2 size={11} style={{ verticalAlign: -2, marginRight: 4 }} />
                  已锁定专属对比机位（每次截屏自动对齐同角度）
                </span>
              ) : (
                "尚未锁定对比机位：在 Studio 摆好接近效果图的视角后点右侧「锁定机位」"
              )}
            </div>

            {pal && (
              <div style={{ display: "flex", alignItems: "center", gap: 5, marginBottom: 8, flexWrap: "wrap" }}>
                <span style={{ fontSize: 10.5, color: "var(--ink-3)" }}>主色板:</span>
                {pal.dominantColors.slice(0, 6).map((c) => (
                  <span
                    key={c.hex}
                    title={`${c.hex} (${Math.round(c.ratio * 100)}%)`}
                    style={{ width: 16, height: 16, borderRadius: 4, background: c.hex, border: "1px solid rgba(255,255,255,0.25)", display: "inline-block" }}
                  />
                ))}
                <span className="mono" style={{ fontSize: 10, color: "var(--ink-3)" }}>
                  天空 {pal.skyAvgHex} · 地面 {pal.groundAvgHex}
                </span>
              </div>
            )}

            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <button className="btn btn-sm" onClick={onPickReferenceFromDesign}>
                <Palette size={12} /> {hasRef ? "更换效果图" : "去设计画布选效果图"}
              </button>
              <button className="btn btn-sm" onClick={onLockCamera}>
                <Lock size={12} color={hasCam ? "var(--green)" : "var(--amber)"} />
                {hasCam ? "更新对比机位" : "锁定当前 Studio 为对比机位"}
              </button>
            </div>
          </div>
        </div>

        {/* 5 Guided Stages */}
        <div style={{ display: "flex", flexDirection: "column", gap: 7 }}>
          {STAGES.map((st) => (
            <button
              key={st.step}
              className="welcome-card"
              style={{ display: "flex", alignItems: "center", gap: 11, padding: "10px 12px" }}
              onClick={() => {
                onRunStage(st.step, st.buildPrompt(director), Boolean(st.compareSheet && hasRef && hasActiveSnapshot));
                requestClose();
              }}
            >
              <div className="welcome-mark" style={{ width: 32, height: 32 }}>
                {st.icon}
              </div>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontWeight: 600, fontSize: 12.5, color: "var(--ink)" }}>{st.title}</div>
                <div style={{ fontSize: 11, color: "var(--ink-3)", marginTop: 2, lineHeight: 1.45 }}>{st.sub}</div>
              </div>
              <span className="btn btn-primary btn-sm" style={{ pointerEvents: "none" }}>
                <Camera size={11} /> 执行
              </span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
};
