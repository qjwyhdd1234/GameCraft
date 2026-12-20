import React, { useCallback, useEffect, useRef, useState } from "react";

import { Boxes, RefreshCw, X } from "lucide-react";
import { EntityInspector } from "./EntityInspector";

export type WorkbenchTab = "entity" | "map" | "playable" | "workbench" | "multi" | "m4";

async function apiJson(url: string, init?: RequestInit): Promise<any> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  const data = await res.json();
  if (!res.ok) throw Error(data.detail || data.error || "请求失败");
  return data;
}

export const CreatorWorkbenchPane: React.FC<{
  tab: WorkbenchTab;
  project: string;
  session?: string;
  pick: { path: string } | null;
  connected: boolean;
  live: boolean;
  onLive: () => void;
  onTabChange: (tab: WorkbenchTab) => void;
  onClose: () => void;
}> = ({ tab, project, session, pick, connected, live, onLive, onTabChange, onClose }) => {
  const [statusMsg, setStatusMsg] = useState<string>("");
  const [lastJson, setLastJson] = useState<string>("");

  // Tab 1: Map & Library
  const [assets, setAssets] = useState<any[]>([]);
  const [mapState, setMapState] = useState<any>(null);
  const [scatterCount, setScatterCount] = useState<number>(24);

  // Tab 2: Playable & Feel Tuning
  const [playSessionId, setPlaySessionId] = useState<string>("");
  const [walkSpeed, setWalkSpeed] = useState<number>(16);
  const [jumpPower, setJumpPower] = useState<number>(50);
  const [commitKeys, setCommitKeys] = useState<string[]>(["walkSpeed"]);

  // Tab 3: Modeling & Layered VFX
  const [inspectedId, setInspectedId] = useState("");
  const [targetIds, setTargetIds] = useState("");
  const selectedIds = Array.from(new Set(targetIds.split(/[,，\s]+/).filter(Boolean)));
  const [drafts, setDrafts] = useState<any[]>([]);
  const [vfxPresets, setVfxPresets] = useState<any[]>([]);
  const [smokeOpacity, setSmokeOpacity] = useState<number>(0.45);
  const [replaceScope, setReplaceScope] = useState<"instance_only" | "selected_references">("instance_only");

  // Tab 4: Multi-Engine
  const [engineCaps, setEngineCaps] = useState<any>(null);
  const [targetEngine, setTargetEngine] = useState<"godot" | "roblox">("godot");
  const [spokenCmd, setSpokenCmd] = useState<string>("把中间那盏灯往右移2米");

  // Tab 5: M4 Creative Card & Adaptive Runs
  const [mustPreserve, setMustPreserve] = useState<string>("雨夜暖光节奏, 三盏营地路灯");
  const [proposal, setProposal] = useState<string>("把场景改成正午晴天强光");
  const [touches, setTouches] = useState("雨夜暖光节奏");
  const [savedCard, setSavedCard] = useState<any>(null);
  const [cardReady, setCardReady] = useState(false);
  const cardUrl = `/api/m4/creative-card/${encodeURIComponent(project)}`;
  const commandSession = JSON.stringify([project, session || ""]);
  const [m4Compare, setM4Compare] = useState<any>(null);
  const [m4Runs, setM4Runs] = useState<any[]>([]);

  useEffect(() => {
    if (tab !== "m4" || !project || cardReady) return;
    let current = true;
    apiJson(cardUrl).then(data => {
      if (!current) return;
      if (!data?.ok) throw new Error();
      setSavedCard(data.card);
      if (data.card) setMustPreserve(data.card.mustPreserve.join("，"));
      setCardReady(true);
    }).catch(() => { if (current) setStatusMsg("读取当前项目创意卡失败，请重新打开创意卡。"); });
    return () => { current = false; };
  }, [tab, project, cardReady, cardUrl]);

  const actionSequence = useRef(0);
  useEffect(() => {
    actionSequence.current++;
    setStatusMsg("");
    setLastJson("");
  }, [tab]);

  const runAction = useCallback(async (label: string, fn: () => Promise<any>) => {
    const request = ++actionSequence.current;
    setStatusMsg(`执行中: ${label}...`);
    try {
      const data = await fn();
      if (request !== actionSequence.current) return null;
      setLastJson(JSON.stringify(data, null, 2));
      if (data?.ok && (data?.batchId || data?.studioId || data?.replacementId)) {
        const state = await apiJson("/api/map-editor/state").catch(() => null);
        if (request !== actionSequence.current) return null;
        if (state?.ok) setMapState(state.state ?? state);
      }
      if (data?.ok !== true) {
        setStatusMsg(`${label} 未完成 · ${data?.error || data?.message || data?.explanation || "未收到成功回执"}`);
        return null;
      }
      const conflicts = data.conflictsWithMustPreserve;
      setStatusMsg(data.status === "partially_undone" ? `已移除 ${data.removedIds.length} 件，保留 ${data.preservedConflicts.length} 件改动` :
        Array.isArray(conflicts) ? (conflicts.length ? `涉及保留项 · ${conflicts.join("、")}，请确认后再调整` : "未匹配到保留项，请复核提议") :
        typeof data.estimatedCount === "number" ? `预计可放置 ${data.estimatedCount} 件，尚未写入` :
        `${label} 完成`);
      return data;
    } catch (err: any) {
      if (request !== actionSequence.current) return null;
      setStatusMsg(`${label} 异常: ${err?.message || String(err)}`);
      return null;
    }
  }, []);

  const refreshAll = useCallback(async () => {
    try {
      const load = (scope: WorkbenchTab, url: string) => scope === tab ? apiJson(url) : null;
      const [a, s, d, v, c, cmp, r] = await Promise.all([
        load("map", "/api/map-editor/assets"),
        load("map", "/api/map-editor/state"),
        load("workbench", "/api/workbench/assets"),
        load("workbench", "/api/workbench/vfx"),
        load("multi", "/api/multi-engine/capabilities"),
        load("m4", "/api/m4/compare?task_type=camp_playable"),
        load("m4", "/api/m4/runs"),
      ]);
      if (a?.assets) setAssets(a.assets);
      if (s?.ok) setMapState(s.state ?? s);
      if (d?.drafts) setDrafts(d.drafts);
      if (v?.presets) setVfxPresets(v.presets);
      if (c?.engines) setEngineCaps(c);
      if (cmp?.ok) setM4Compare(cmp);
      if (r?.runs) setM4Runs(r.runs.filter((run: any) => run.projectId === project));
    } catch {
      setStatusMsg("读取数据失败，请刷新重试");
    }
  }, [tab, project]);

  useEffect(() => {
    void refreshAll();
    const update = () => { if (tab === "map") void refreshAll(); };
    window.addEventListener("gamecraft-map-updated", update);
    return () => window.removeEventListener("gamecraft-map-updated", update);
  }, [refreshAll, project, tab]);

  const batches = (mapState?.batches ?? []).filter((b: any) => !b.meta?.projectId || b.meta.projectId === project);
  const recentBatch = batches[0];
  const undoBatch = batches.find((b: any) => b.status === "committed");

  const tabs: [WorkbenchTab, string][] = [
    ["entity", "实体配置"], ["map", "地图素材"], ["playable", "可玩样板"],
    ["workbench", "建模特效"], ["multi", "多引擎"], ["m4", "创意卡"],
  ];
  return (
    <aside className="gc-creator" aria-label="创作工作台">
      <header className="gc-row">
        <Boxes size={17}/><strong>创作工作台</strong>
        <button onClick={onLive} title="切到实时 3D 并重新探测 Studio">
          <i className={connected ? "gc-dot ready" : "gc-dot"}/>
          {connected ? live ? "实机视口" : "查看实机" : "连接实机"}
        </button>
        {tab !== "entity" && <button aria-label="刷新工作台" onClick={refreshAll}><RefreshCw size={14}/></button>}
        <button aria-label="关闭工作台" onClick={onClose}><X size={16}/></button>
      </header>
      <nav aria-label="工作台页面">
        {tabs.map(([key,label]) => <button key={key} aria-pressed={tab===key} onClick={()=>{
          onTabChange(key); setLastJson(""); setStatusMsg("");
        }}>{label}</button>)}
      </nav>
      <div className="gc-scroll" key="content">
        <div hidden={tab !== "entity"}>
          <EntityInspector project={project} pick={pick} connected={connected} onTarget={setInspectedId}/>
        </div>
        {tab !== "entity" && statusMsg && <div role="status" className="gc-notice">{statusMsg}</div>}
        {tab === "workbench" && (
          <div className="gc-notice">
            <div>{pick ? "当前点选 · " + pick.path : "在实机点选对象，或在实体配置中读取 Studio 当前选择。"}</div>
            <button disabled={!inspectedId} onClick={()=>setTargetIds(inspectedId)}>使用选中对象的标识</button>
          </div>
        )}
        {tab === "playable" && <div className="gc-notice">这里调整样板的公共手感。单独调整角色，请使用「实体配置」。</div>}
        {tab === "map" && (
          <div style={{ display: "grid", gap: 10 }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button className="btn btn-primary sm" onClick={() => runAction("生成三盏灯验收场景", () => apiJson("/api/scene-tx/setup-three-lamps", { method: "POST", body: "{}" }))}>生成三盏灯验收场</button>
              <button className="btn btn-primary sm" onClick={() => runAction("生成营地样板", () => apiJson("/api/map-editor/setup-camp", { method: "POST", body: "{}" }))}>生成营地样板</button>
              <button className="btn btn-ghost sm" onClick={() => runAction("撒点预估", () => apiJson("/api/map-editor/scatter/estimate", { method: "POST", body: JSON.stringify({ projectId: project, assetIds: ["camp_pine_tree"], region: [-40, -40, 40, 40], maxItems: scatterCount, seed: 42 }) }))}>撒点预估 ({scatterCount})</button>
              <button className="btn btn-ghost sm" onClick={() => runAction("执行区域撒点", () => apiJson("/api/map-editor/scatter/apply", { method: "POST", body: JSON.stringify({ projectId: project, assetIds: ["camp_pine_tree"], region: [-40, -40, 40, 40], maxItems: scatterCount, seed: 42 }) }))}>执行撒点</button>
              <button className="btn btn-ghost sm" disabled={!undoBatch} onClick={() => runAction("冲突感知撤销", () => apiJson("/api/map-editor/undo", { method: "POST", body: JSON.stringify({ batchId: undoBatch.batchId, skipConflicts: true }) }))}>撤销上一批</button>
            </div>
            {recentBatch && (
              <div className="gc-notice" role="status">
                {recentBatch.label} · {recentBatch.status === "undone" ? "已撤销" :
                  recentBatch.status === "partially_undone" ? "部分已撤销，仍有用户改动" :
                  `已核对 ${recentBatch.objectIds.length} 件`}
              </div>
            )}
            <label style={{ fontSize: 12 }}>撒点数量: <input type="range" min={5} max={80} value={scatterCount} onChange={(e) => setScatterCount(Number(e.target.value))} /> {scatterCount}</label>
            <div style={{ fontSize: 12, color: "var(--ink-2)" }}>统一素材库资产数: {assets.length} ｜ 已锁定对象: {Object.keys(mapState?.lockedObjects || {}).length}</div>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              {assets.slice(0, 10).map((a) => (
                <span key={a.assetId} style={{ padding: "4px 8px", borderRadius: 6, background: "rgba(255,255,255,0.06)", fontSize: 11 }}>{a.name} ({a.category})</span>
              ))}
            </div>
          </div>
        )}

        {tab === "playable" && (
          <div style={{ display: "grid", gap: 10 }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button className="btn btn-primary sm" onClick={async () => {
                const res = await runAction("创建雨夜找路会话", () => apiJson("/api/playable/create", { method: "POST", body: JSON.stringify({ templateId: "rainy_night_wayfinding", deployNow: false }) }));
                if (res?.session?.sessionId) setPlaySessionId(res.session.sessionId);
              }}>创建雨夜找路样板</button>
              <span style={{fontSize: 12, color: "var(--ink-2)"}}>请使用测试副本。部署会改变场景时间和雾效。</span>
              {playSessionId && (
                <>
                  <button className="btn btn-ghost sm" onClick={() => runAction("部署到 Studio", () => apiJson(`/api/playable/${playSessionId}/deploy`, { method: "POST", body: "{}" }))}>部署到测试场景</button>
                  <button className="btn btn-ghost sm" onClick={() => runAction("切换手感: 稳重", () => apiJson(`/api/playable/${playSessionId}/variant`, { method: "POST", body: JSON.stringify({ variant: "grounded" }) }))}>方案A 稳重</button>
                  <button className="btn btn-ghost sm" onClick={() => runAction("切换手感: 灵敏", () => apiJson(`/api/playable/${playSessionId}/variant`, { method: "POST", body: JSON.stringify({ variant: "responsive" }) }))}>方案B 灵敏</button>
                  <button className="btn btn-ghost sm" onClick={() => runAction("选择性写回", () => apiJson(`/api/playable/${playSessionId}/commit`, { method: "POST", body: JSON.stringify({ keys: commitKeys }) }))}>仅写回选中项 ({commitKeys.join(",")})</button>
                  <button className="btn btn-ghost sm" onClick={() => runAction("放弃未写回调参", () => apiJson(`/api/playable/${playSessionId}/discard`, { method: "POST", body: "{}" }))}>放弃未写回</button>
                </>
              )}
            </div>
            <div style={{ display: "flex", gap: 16, flexWrap: "wrap", fontSize: 12 }}>
              <label>步速 WalkSpeed ({walkSpeed}): <input type="range" min={8} max={32} value={walkSpeed} onChange={(e) => {
                const v = Number(e.target.value); setWalkSpeed(v);
                if (playSessionId) runAction("热调步速", () => apiJson(`/api/playable/${playSessionId}/tune`, { method: "POST", body: JSON.stringify({ patch: { walkSpeed: v } }) }));
              }} /></label>
              <label>跳跃 JumpPower ({jumpPower}): <input type="range" min={25} max={80} value={jumpPower} onChange={(e) => {
                const v = Number(e.target.value); setJumpPower(v);
                if (playSessionId) runAction("热调跳跃", () => apiJson(`/api/playable/${playSessionId}/tune`, { method: "POST", body: JSON.stringify({ patch: { jumpPower: v } }) }));
              }} /></label>
              <label><input type="checkbox" checked={commitKeys.includes("walkSpeed")} onChange={(e) => setCommitKeys(e.target.checked ? [...new Set([...commitKeys, "walkSpeed"])] : commitKeys.filter((k) => k !== "walkSpeed"))} /> 写回步速</label>
              <label><input type="checkbox" checked={commitKeys.includes("jumpPower")} onChange={(e) => setCommitKeys(e.target.checked ? [...new Set([...commitKeys, "jumpPower"])] : commitKeys.filter((k) => k !== "jumpPower"))} /> 写回跳跃</label>
            </div>
          </div>
        )}

        {tab === "workbench" && (
          <div style={{ display: "grid", gap: 10 }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <button className="btn btn-primary sm" onClick={async () => {
                await runAction("创建铁艺路灯草稿", () => apiJson("/api/workbench/assets/draft", { method: "POST", body: JSON.stringify({ name: "IronStormLantern", category: "lighting", dimensions: [1.4, 2.8, 1.4], vfxSockets: [{ name: "lantern_flame", offset: [0, 1.1, 0] }] }) }));
                refreshAll();
              }}>新建路灯草稿 (含挂点)</button>
              <input aria-label="目标物件 ID" value={targetIds} onChange={e => setTargetIds(e.target.value)} placeholder="物件 ID，多个用逗号分隔" style={{ minWidth: 215, padding: 6 }} />
              <select value={replaceScope} onChange={(e) => setReplaceScope(e.target.value as any)} style={{ background: "#1e293b", color: "#e2e8f0", borderRadius: 6, padding: "4px 8px", fontSize: 12 }}>
                <option value="instance_only">仅替换当前实例 (instance_only)</option>
                <option value="selected_references">替换选中引用 (selected_references)</option>
              </select>
              <button className="btn btn-ghost sm" disabled={!drafts.length || !selectedIds.length || (replaceScope === "instance_only" && selectedIds.length !== 1)} onClick={() => runAction("原地替换", () => apiJson("/api/workbench/assets/replace-in-place", { method: "POST", body: JSON.stringify({ targetObjectIds: selectedIds, draftId: drafts[drafts.length - 1]?.draftId, scope: replaceScope, registerToLibrary: true }) }))}>原地替换并入库</button>
              <button className="btn btn-ghost sm" onClick={() => runAction("回滚替换", () => apiJson("/api/workbench/assets/rollback", { method: "POST", body: "{}" }))}>回滚上一版</button>
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", fontSize: 12 }}>
              <button className="btn btn-ghost sm" onClick={() => runAction("离线近似预览", () => apiJson("/api/workbench/vfx/wind_lantern_flame/preview", { method: "POST", body: "{}" }))}>离线近似预览 (approximate_preview)</button>
              <label>单层调节·烟雾透明度 ({smokeOpacity}): <input type="range" min={0.05} max={1} step={0.05} value={smokeOpacity} onChange={(e) => {
                const v = Number(e.target.value); setSmokeOpacity(v);
                runAction("隔离调整烟雾层", () => apiJson("/api/workbench/vfx/wind_lantern_flame/layer/layer_smoke", { method: "POST", body: JSON.stringify({ patch: { params: { opacity: v } } }) }));
              }} /></label>
              <button className="btn btn-primary sm" disabled={selectedIds.length !== 1} onClick={() => runAction("挂载到实机挂点", () => apiJson("/api/workbench/vfx/wind_lantern_flame/attach", { method: "POST", body: JSON.stringify({ targetObjectId: selectedIds[0], socketName: "lantern_flame", registerToLibrary: true }) }))}>挂载到所选物件（效果待实机查看）</button>
            </div>
            <div style={{ fontSize: 12, color: "var(--ink-2)" }}>资产草稿数: {drafts.length} ｜ 分层特效预设数: {vfxPresets.length}</div>
          </div>
        )}

        {tab === "multi" && (
          <div style={{ display: "grid", gap: 10 }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <select value={targetEngine} onChange={(e) => setTargetEngine(e.target.value as any)} style={{ background: "#1e293b", color: "#e2e8f0", borderRadius: 6, padding: "4px 8px", fontSize: 12 }}>
                <option value="godot">Godot 4 (.tscn)</option>
                <option value="roblox">Roblox Studio</option>
              </select>
              <button className="btn btn-ghost sm" onClick={() => runAction("重置 Godot 三盏灯 .tscn", () => apiJson("/api/multi-engine/godot/fixture", { method: "POST", body: "{}" }))}>重置 Godot 三盏灯</button>
              <input value={spokenCmd} onChange={(e) => setSpokenCmd(e.target.value)} style={{ flex: 1, minWidth: 200, background: "#1e293b", color: "#e2e8f0", border: "1px solid rgba(148,163,184,0.25)", borderRadius: 6, padding: "5px 8px", fontSize: 12 }} />
              <button className="btn btn-primary sm" onClick={() => runAction(`执行 (${targetEngine})`, () => apiJson("/api/multi-engine/execute", { method: "POST", body: JSON.stringify({ engine: targetEngine, utterance: spokenCmd, sessionId: commandSession }) }))}>执行口头指令</button>
              <button className="btn btn-ghost sm" onClick={() => runAction(`撤销 (${targetEngine})`, () => apiJson("/api/multi-engine/execute", { method: "POST", body: JSON.stringify({ engine: targetEngine, utterance: "撤销刚才的移动", sessionId: commandSession }) }))}>撤销</button>
              <button className="btn btn-ghost sm" onClick={() => runAction("测试不支持能力预检", () => apiJson("/api/multi-engine/execute", { method: "POST", body: JSON.stringify({ engine: "godot", utterance: "上传到 Open Cloud", sessionId: commandSession }) }))}>测试不支持预检</button>
            </div>
            {engineCaps?.engines && (
              <div style={{ fontSize: 11, color: "var(--ink-2)" }}>
                能力等同声明: {String(engineCaps.parityClaim)} ｜ Godot 不支持项: {Object.entries(engineCaps.engines.godot || {}).filter(([, v]: any) => v.status === "unsupported").map(([k]) => k).join(", ")}
              </div>
            )}
          </div>
        )}

        {tab === "m4" && (
          <div style={{ display: "grid", gap: 10 }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <input disabled={!cardReady} value={mustPreserve} onChange={(e) => setMustPreserve(e.target.value)} placeholder="必须保留项 (逗号分隔)" style={{ flex: 1, minWidth: 200, background: "#1e293b", color: "#e2e8f0", border: "1px solid rgba(148,163,184,0.25)", borderRadius: 6, padding: "5px 8px", fontSize: 12 }} />
              <button className="btn btn-primary sm" disabled={!cardReady} onClick={() => runAction("保存创意卡", () => apiJson("/api/m4/creative-card", { method: "POST", body: JSON.stringify({ projectId: project, playerRole: "雨夜旅人", coreLoop: "辨光找路 -> 抵达营地", targetEmotion: "先紧张后安心", uniqueRule: "微光辨路", ...savedCard, mustPreserve: mustPreserve.split(/[,，]/).map((s) => s.trim()).filter(Boolean) }) }))}>保存创意卡</button>
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <input value={proposal} onChange={(e) => setProposal(e.target.value)} placeholder="待评审扩展提议" style={{ flex: 1, minWidth: 200, background: "#1e293b", color: "#e2e8f0", border: "1px solid rgba(148,163,184,0.25)", borderRadius: 6, padding: "5px 8px", fontSize: 12 }} />
              <input value={touches} onChange={e => setTouches(e.target.value)} aria-label="提议涉及的要素" placeholder="提议涉及的要素（逗号分隔）" />
              <button className="btn btn-ghost sm" disabled={!cardReady || !touches.trim()} onClick={() => runAction("创意卡冲突评审", () => apiJson(`${cardUrl}/evaluate`, { method: "POST", body: JSON.stringify({ proposal, touches: touches.split(/[,，]/).map(s => s.trim()).filter(Boolean) }) }))}>评估扩展影响</button>
              <button className="btn btn-primary sm" onClick={async () => {
                await runAction("策略推演", () => apiJson("/api/m4/run", { method: "POST", body: JSON.stringify({ projectId: project, modelId: "gemini-pro", taskType: "camp_playable", taskProfile: "clear_new_gameplay", originalSnapshot: { version: "orig" }, modules: [{ name: "lighting", firstPass: true }, { name: "pathfinding", firstPass: false, reworkPass: true }] }) }));
                refreshAll();
              }}>模拟局部返工</button>
            </div>
            <div style={{ fontSize: 13, color: "var(--ink-2)" }}>示例推演只估算时间和费用，不运行模型、不改动工程，也不计入学习样本。</div>
            {m4Compare && (
              <div style={{ fontSize: 11, color: "var(--ink-2)" }}>
                同预算推荐策略: <b>{m4Compare.recommendedStrategy}</b> ({m4Compare.reason}) ｜ 历史推演数: {m4Runs.length}
              </div>
            )}
          </div>
        )}

        {tab !== "entity" && lastJson && (<details><summary>查看操作回执</summary>
          <pre style={{ marginTop: 14, maxHeight: 240, overflow: "auto", padding: 10, borderRadius: 8, background: "rgba(2,6,23,0.85)", border: "1px solid rgba(148,163,184,0.2)", fontSize: 11, color: "#cbd5e1" }}>
            {lastJson}
          </pre></details>
        )}
      </div>
    </aside>
  );
};
