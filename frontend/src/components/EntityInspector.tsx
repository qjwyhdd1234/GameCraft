import { getAuthHeaders } from "../api";
import React, { useEffect, useRef, useState } from "react";
import { Check, Crosshair, RefreshCw, Search, Undo2, UserRound, Trash2 } from "lucide-react";

type Value = string | number | boolean;
type Field = { label: string; value: Value; min?: number; max?: number; custom?: boolean; locked?: boolean };
type Target = { path: string; name: string; id: string; objectId: string; className: string; character: boolean };
type Snapshot = { entity: Target & { fields: Record<string, Field> }; token: string; canUndo: boolean };
export type DraftPreview = {
  name: string; path?: string; values: Record<string, Value>; dirty: number;
  fields: Record<string, Field>; blocked: boolean; edit: (values: Record<string, Value>) => void;
};
type Profile = { name: string; values: Record<string, Value> };

const template: Record<string, Field> = {
  WalkSpeed: { label: "移动速度", value: 16, min: 0, max: 500 },
  MaxHealth: { label: "生命上限", value: 100, min: 1, max: 1000000 },
  Health: { label: "当前生命", value: 100, min: 0.01, max: 1000000 },
  JumpPower: { label: "跳跃力度", value: 50, min: 0, max: 500 },
  JumpHeight: { label: "跳跃高度", value: 7.2, min: 0, max: 500 },
  AutoRotate: { label: "自动朝向", value: true },
};

export function EntityInspector({ project, pick, connected, onTarget, onDraftChange, externalPatch, applyTrigger }: {
  project: string; pick: { path: string } | null; connected: boolean;
  onTarget: (id: string) => void;
  onDraftChange?: (preview: DraftPreview) => void;
  externalPatch?: { seq: number; field: string; value: number } | null;
  applyTrigger?: number;
}) {
  const [snap, setSnap] = useState<Snapshot | null>(null);
  const [query, setQuery] = useState("");
  const [list, setList] = useState<{ studioId: string; items: Target[] } | null>(null);
  const [draft, setDraft] = useState<Record<string, Value>>({});
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const generation = useRef(0);
  const [name, setName] = useState("");
  const storage = "gc.role-presets.v1:" + project;
  const [profiles, setProfiles] = useState<Profile[]>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(storage) || "[]");
      return Array.isArray(saved) ? saved.filter(x => x && typeof x.name === "string" && x.values) : [];
    } catch { return []; }
  });
  const entity = snap?.entity;
  const fields = entity?.fields ?? template;
  const values: Record<string, Value> = {};
  const changes: Record<string, Value> = {};
  let invalid = false;
  for (const [k,f] of Object.entries(fields)) {
    const v = f.locked ? f.value : (draft[k] ?? f.value);
    const value = typeof f.value === "number" ? (v === "" ? NaN : Number(v)) : v;
    if (typeof value !== typeof f.value || (typeof value === "number" &&
        (!Number.isFinite(value) || value < (f.min ?? -Infinity) || value > (f.max ?? Infinity)))) invalid = true;
    values[k] = value;
    if (!f.locked && value !== f.value) changes[k] = value;
  }
  const badHealth = Number(values.Health) > Number(values.MaxHealth);
  const dirty = Object.keys(changes).length;
  const blocked = !!busy || invalid || badHealth;
  React.useLayoutEffect(() => {
    onDraftChange?.({
      name: entity?.name || "标准角色试测体", path: entity?.path, values, dirty, fields,
      blocked: blocked || !!(pick && !entity) || !!(pick && error && dirty),
      edit: next => setDraft(prev => ({ ...prev, ...next })),
    });
  }, [snap, pick?.path, blocked, error, dirty, JSON.stringify(values)]);

  useEffect(() => {
    if (!externalPatch) return;
    setDraft((prev) => ({ ...prev, [externalPatch.field]: externalPatch.value }));
    setNote(`舞台试测：已将 ${externalPatch.field} 调为 ${externalPatch.value}（未写入实机）`);
  }, [externalPatch]);

  useEffect(() => {
    if (!applyTrigger) return;
    if (snap && dirty > 0 && !blocked) {
      void request("apply", { changes });
    } else if (!snap) {
      setNote("请先在实机或地图里选中一个实体角色后再应用到实机");
    }
  }, [applyTrigger]);

  async function request(op: string, extra: object = {}) {
    const gen = ++generation.current;
    setBusy(op); setError(""); setNote("");
    try {
      const res = await fetch("/api/workbench/entities", { method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ op, token: snap?.token, ...extra }) });
      const data = await res.json();
      if (gen !== generation.current) return;
      if (!res.ok || !data.ok) throw Error(data.error || "实机暂时不可用");
      if (op === "list") { setList(data); return; }
      setList(null); setSnap(data); setDraft({}); setName("");
      onTarget(data.entity.objectId || "");
      setNote(op === "apply" ? "修改已写入，实机回读一致" : op === "undo" ? "已撤销，实机回读一致" : "已读取当前选择");
    } catch (e) {
      if (gen !== generation.current) return;
      setError(e instanceof Error ? e.message : "读取失败");
      if (["inspect", "select"].includes(op)) { setSnap(null); onTarget(""); }
    } finally {
      if (gen === generation.current) setBusy("");
    }
  }

  useEffect(() => {
    if (!pick) return;
    onTarget("");
    if (dirty) {
      setError("选择已改变，原草稿仍在。保存预设或放弃修改后，点击「读取选中」。");
      return;
    }
    void request("inspect", { path: pick.path });
  }, [pick]);

  function persist(next: Profile[]) {
    try { localStorage.setItem(storage, JSON.stringify(next)); setProfiles(next); setError(""); return true; }
    catch { setError("预设未保存，请检查本机存储空间"); return false; }
  }
  function saveProfile() {
    const saved = Object.fromEntries(Object.entries(values).filter(([key]) => key in template));
    if (persist([...profiles, { name: name.trim(), values: saved }])) {
      setNote("已保存到本机项目预设"); setName("");
    }
  }
  function loadProfile(profile: Profile) {
    const compatible = Object.fromEntries(Object.entries(profile.values).filter(([k]) => k in fields && k in template));
    setDraft(prev => ({ ...prev, ...compatible }));
    setNote("已载入「" + profile.name + "」，仅更改匹配字段的草稿"); setError("");
  }
  function read(op: string, extra?: object) {
    if (dirty && !window.confirm("要放弃当前还未应用的草稿吗？")) return;
    setDraft({});
    void request(op, extra);
  }
  return (
    <div className="gc-inspector">
      <form className="gc-row" onSubmit={e=>{ e.preventDefault(); if (!busy) void request("list", {query}); }}>
        <label className="gc-search"><Search size={14}/><input aria-label="搜索实机对象" placeholder="角色、部件或灯光名称" value={query} onChange={e=>setQuery(e.target.value)}/></label>
        <button disabled={!!busy}>查找</button>
        <button type="button" disabled={!!busy} onClick={()=>read("inspect")}><Crosshair size={13}/>读取选中</button>
      </form>
      {list && <div className="gc-results">
        <div className="gc-row"><small>{list.items.length ? "实机对象 · " + list.items.length + (list.items.length === 100 ? "，请细化搜索" : "") : "未找到对象"}</small><button onClick={()=>setList(null)}>收起</button></div>
        {list.items.map((item,i)=><button type="button" key={i} disabled={!!busy} onClick={()=>read("select",{id:item.id, path:item.path,studioId:list.studioId})}>
          <b>{item.name}</b><small>{item.character ? "角色" : item.className} · {item.path}</small></button>)}
      </div>}
      <div className="gc-target">
        <UserRound size={18}/><div><b>{entity?.name || "角色预设"}</b>
          <small>{entity ? (entity.character ? "角色" : entity.className) + " · " + entity.path :
            (connected ? "在右侧实机画面点选对象，或读取 Studio 当前选择。" : "未连接 Studio。可先在本机配置角色，连接后载入。")}</small>
        </div>
      </div>
      {busy && <small role="status"><RefreshCw size={12}/> 正在与实机同步…</small>}
      {error ? <div className="gc-error" role="alert">{error}</div> : note && <div className="gc-ok" role="status">{note}</div>}
      {entity && !entity.objectId && <button disabled={!!busy} onClick={()=>read("bind")} title="在选中对象上添加 GameCraftObjectId 属性">{entity.id ? "添加建模对象标识" : "添加对象标识以启用编辑"}</button>}
      <fieldset disabled={!!busy} className="gc-fields">
        <legend>{entity ? "实机属性" : "角色基础数据"}</legend>
        {!Object.keys(fields).length && <small>此模型没有可编辑字段。请选择模型下的部件，或在 Studio 中为它设置自定义属性。</small>}
        {Object.entries(fields).sort(([,a],[,b])=> Number(!!a.custom)-Number(!!b.custom) || a.label.localeCompare(b.label,"zh-CN")).map(([key,f])=>{
          const v = draft[key] ?? f.value;
          const isLocked = Boolean(f.locked);
          return <label key={key} className={key in changes ? "changed" : ""}>
            <span>{f.label}<small>{f.custom ? "自定义属性" : key}{isLocked ? " · 已锁定（只读保护）" : ""}{key in changes ? " · 原值 " + String(f.value) : ""}</small></span>
            {typeof f.value === "boolean" ?
              <input type="checkbox" checked={!!v} disabled={isLocked} onChange={e=>setDraft({...draft,[key]:e.target.checked})}/> :
              <input type={typeof f.value === "number" ? "number" : "text"} step="any" min={f.min} max={f.max} disabled={isLocked} value={String(v)} onChange={e=>setDraft({...draft,[key]:e.target.value})}/>}
          </label>;
        })}
      </fieldset>
      {(invalid || badHealth) && <div className="gc-error" role="alert">{badHealth ? "当前生命不能超过上限" : "请检查字段范围和空值"}</div>}
      {(!entity || entity.character) && <div className="gc-presets">
        <b>本机角色预设</b>
        <div className="gc-row">
          <input placeholder="预设名，如巡逻守卫" aria-label="角色预设名称" maxLength={48} value={name} onChange={e=>setName(e.target.value)}/>
          <button disabled={blocked || !name.trim() || profiles.some(x=>x.name===name.trim())} onClick={saveProfile}>另存预设</button>
        </div>
        {profiles.map(p=><div key={p.name} className="gc-row">
          <span>{p.name}</span><button disabled={!!busy} onClick={()=>loadProfile(p)}>载入草稿</button>
          <button title={"移除预设 " + p.name} onClick={()=>{if(window.confirm("移除此本机预设？")) persist(profiles.filter(x=>x!==p));}}><Trash2 size={13}/></button>
        </div>)}
      </div>}
      <footer className="gc-row">
        <button disabled={!dirty || !!busy} onClick={()=>{setDraft({});setError("");setNote("");}}>重置</button>
        {snap && <button disabled={!snap.canUndo || !!busy || !!dirty} onClick={()=>request("undo")}><Undo2 size={13}/>撤销</button>}
        <button className="gc-primary" disabled={!entity?.id || !dirty || blocked} onClick={()=>request("apply",{changes})}>
          <Check size={14}/>{entity ? "应用到选中对象" + (dirty ? " · "+dirty : "") : "待选择实机角色"}
        </button>
      </footer>
    </div>
  );
}
