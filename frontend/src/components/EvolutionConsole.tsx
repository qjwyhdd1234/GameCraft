import React, { useCallback, useEffect, useRef, useState } from "react";

import { Cpu, History, GitPullRequest, GitFork, GitMerge, Palette, Undo2, RefreshCw, X } from "lucide-react";
import { apiFetch } from "../api";

interface EvoLogRecord {
  snapshot_id: string;
  created_at: number;
  title: string;
  tier: string;
  status: string;
  base_version: string;
  git_head?: string;
  touched_files?: string[];
  executor?: string;
  error?: string;
  rolled_back_at?: number | null;
}

interface EvoStatus {
  baseVersion: string;
  gitEnabled: boolean;
  gitHead: string;
  activeSnapshotId: string | null;
  pendingVerifySnapshotId: string | null;
  lastHealthyAt: number | null;
  lastRecoveryReport: {
    snapshotId?: string;
    reason?: string;
    rolledBack?: boolean;
    conflicts?: string[];
    missingBackups?: string[];
    verifyFailed?: string[];
  } | null;
  protectedPaths: string[];
  snapshotCount: number;
  logs?: EvoLogRecord[];
  recentLogs: EvoLogRecord[];
}

interface OverlayEntry {
  id: string;
  kind: string;
  title: string;
  enabled: boolean;
  updatedAt?: number;
  file?: string;
}

interface FleetExecutor {
  id: string;
  kind: string;
  name: string;
  role: string;
  available: boolean;
  path?: string;
  version?: string;
}

interface FleetData {
  executors: FleetExecutor[];
  authorization: {
    authorized: boolean;
    policy: string;
    allowedExecutors: string[];
  };
}

interface BasePlan {
  ok: boolean;
  mode?: string;
  targetRef?: string;
  currentHead?: string;
  targetHead?: string;
  userCommits?: number;
  baseCommits?: number;
  overlayCount?: number;
  overlappingFiles?: string[];
  workingTreeDirty?: boolean;
  riskLevel?: string;
  error?: string;
}

interface Props {
  onClose: () => void;
  onReplayOnboarding?: () => void;
  onToast: (msg: string) => void;
}

type Proposal = {
  proposal_id: string; title: string; request: string; status: string; tier: string; stage?: string;
  reason?: string; executor_id?: string; touched_files?: string[]; error?: string;
};
const pages = [
  ["snapshots","进化记录", History], ["proposal","提出修改", GitPullRequest],
  ["overlays","界面样式", Palette], ["fleet","执行器授权", Cpu], ["upgrade","版本合并", GitMerge],
] as const;
type TabKey = typeof pages[number][0];
const statusNames: Record<string,string> = {
  pending_confirm:"待确认", pending_verify:"待验证", applied:"已应用", rolled_back:"已撤回",
  recovery_failed:"恢复未完成", partial_rollback:"部分撤回", failed:"失败", running:"执行中", cancelled:"已取消",
};
async function read(url: string, body?: object, method = body ? "POST" : "GET") {
  const response = await apiFetch(url, {
    method,
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  const data = await response.json();
  if (!response.ok || data.ok === false) throw Error(data.error || data.detail || data.reason || data.stage || "操作未完成");
  return data;
}

export const EvolutionConsole: React.FC<Props> = ({onClose, onToast, onReplayOnboarding}) => {
  const [tab, setTab] = useState<TabKey>("snapshots");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState<EvoStatus|null>(null);
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [request, setRequest] = useState("");
  const [paths, setPaths] = useState("");
  const [fleet, setFleet] = useState<FleetData|null>(null);
  const [overlays, setOverlays] = useState<OverlayEntry[]>([]);
  const [css, setCss] = useState("");
  const [styleTitle, setStyleTitle] = useState("");
  const [targetRef, setTargetRef] = useState("github/main");
  const [plan, setPlan] = useState<BasePlan|null>(null);
  const [upgradeResult, setUpgradeResult] = useState("");
  const [closing, setClosing] = useState(false);
  const closeTimerRef = useRef<number | null>(null);
  const epoch = useRef(0);
  const closeButton = useRef<HTMLButtonElement>(null);
  const root = useRef<HTMLDivElement>(null);

  const requestClose = useCallback(() => {
    if (busy || closing) return;
    setClosing(true);
    if (closeTimerRef.current !== null) window.clearTimeout(closeTimerRef.current);
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      onClose();
    }, 185);
  }, [busy, closing, onClose]);

  useEffect(() => () => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  }, []);
  const running = proposals.some(p=>p.status==="running");
  const report = status?.lastRecoveryReport;
  const logs = status?.logs ?? status?.recentLogs ?? [];
  const auth = fleet?.authorization;

  const refresh = useCallback(async (force=false) => {
    const current = ++epoch.current;
    setLoading(true);
    try {
      if (tab==="snapshots" || tab==="proposal") {
        const [st,pr] = await Promise.all([read("/api/evolution/status?limit=30"),read("/api/evolution/proposals")]);
        if (current!==epoch.current) return;
        setStatus(st); setProposals(pr.proposals || []);
      } else if (tab==="overlays") {
        const data = await read("/api/evolution/overlays");
        if (current===epoch.current) setOverlays(data.overlays || []);
      } else if (tab==="fleet") {
        const data = await read("/api/fleet/discover?force="+force);
        if (current===epoch.current) setFleet(data);
      }
    } catch (e) {
      if(current===epoch.current) setError("读取失败 · "+String(e));
    } finally {
      if(current===epoch.current) setLoading(false);
    }
  },[tab]);
  useEffect(()=>{
    setError("");
    void refresh();
    return ()=>{epoch.current++};
  },[refresh]);
  useEffect(()=>{
    if (!running || busy || !["snapshots","proposal"].includes(tab)) return;
    const id=window.setInterval(()=>void refresh(),2500);
    return ()=>window.clearInterval(id);
  },[running,busy,tab,refresh]);
  useEffect(()=>{
    const previous=document.activeElement;
    closeButton.current?.focus();
    return ()=>{if(previous instanceof HTMLElement) previous.focus()};
  },[]);
  async function act(fn:()=>Promise<unknown>, success:string, fail="操作未完成") {
    if(busy) return;
    setBusy(true); setError("");
    try {
      await fn();
      onToast(success);
    } catch(e) {
      const message=fail+"，"+(e instanceof Error ? e.message : String(e));
      setError(message);onToast(message);
    } finally {
      await refresh();setBusy(false);
    }
  }
  const updateAuth=(patch:object)=>act(()=>read("/api/fleet/authorize",patch),"授权策略已更新");
  const submit=()=>act(async()=>{
    await read("/api/evolution/propose",{request:request.trim(),touchedFiles:paths.split("\n").map(x=>x.trim()).filter(Boolean),source:"console",autoExecuteIfAllowed:false});
    setRequest("");setPaths("");
  },"提案已生成，请核对后确认");
  const openProposals = proposals.filter(p=>p.status==="pending_confirm" || p.status==="running");
  const title=pages.find(([key])=>key===tab)![1];
  const stateBadge=(state:string)=><span className={"gc-badge state-"+state}>{statusNames[state] ?? state}</span>;
  return <div className={`mc-evo-console-backdrop ${closing ? "closing" : ""}`} onMouseDown={e=>{if(e.target===e.currentTarget && !busy)requestClose()}}>
    <div role="dialog" aria-modal="true" aria-label="自进化" className="gc-evo" ref={root} onKeyDown={e=>{
      if(e.key==="Escape" && !busy){e.stopPropagation();requestClose()}
      if(e.key==="Tab"){
        const nodes=root.current?.querySelectorAll<HTMLElement>("button:enabled,input:enabled,textarea:enabled,select:enabled,summary");
        if(!nodes?.length)return;
        const first=nodes[0],last=nodes[nodes.length-1];
        if(e.shiftKey && document.activeElement===first){e.preventDefault();last.focus()}
        if(!e.shiftKey && document.activeElement===last){e.preventDefault();first.focus()}
      }
    }}>
      <nav aria-label="自进化功能">
        <h2><GitFork size={19}/>自进化</h2>
        {pages.map(([key,label,Icon])=><button key={key} aria-pressed={key===tab} disabled={busy} onClick={()=>setTab(key)}>
          <Icon size={15}/>{label}{key==="proposal" && !!openProposals.length && <b>{openProposals.length}</b>}
        </button>)}
        <div className="gc-nav-end">
          {onReplayOnboarding && <button disabled={busy} onClick={()=>{onClose();onReplayOnboarding()}}>重看语音引导</button>}
          <small>GameCraft {status?.baseVersion && " · "+status.baseVersion}</small>
        </div>
      </nav>
      <main>
        <header className="gc-row">
          <strong>{title}</strong>
          {tab!=="upgrade" && <button disabled={loading || busy} onClick={()=>{setError("");void refresh(true)}}><RefreshCw size={13}/>{loading?"读取中":"刷新"}</button>}
          <button aria-label="关闭自进化" disabled={busy} ref={closeButton} onClick={requestClose}><X size={16}/></button>
        </header>
        <div className="gc-scroll" key={tab}>
          {error && <div role="alert" className="gc-error">{error}</div>}
          {tab==="snapshots" && <>
            <div className="gc-summary">
              <div><small>可追踪快照</small><b>{status?.snapshotCount ?? "—"}</b></div>
              <div><small>受保护路径</small><b>{status?.protectedPaths?.length ?? "—"}</b></div>
              <div><small>当前状态</small><b>{!status?"正在读取":running?"执行中":status.pendingVerifySnapshotId?"待验证":report?.conflicts?.length?"存在冲突":status.activeSnapshotId?"已应用修改":"基础版本"}</b></div>
            </div>
            {report && <div className={report.rolledBack?"gc-notice":"gc-error"}>
              <b>{report.rolledBack?"已恢复上一版本":"上次恢复报告"}</b> {report.reason}
              {report.conflicts?.map(x=><div key={x}>已保留当前内容 · {x}</div>)}
              {report.missingBackups?.map(x=><div key={x}>缺少备份 · {x}</div>)}
              {report.verifyFailed?.map(x=><div key={x}>校验失败 · {x}</div>)}
            </div>}
            <div className="gc-row">
              <strong>最近修改</strong>
              <button disabled={busy || !logs.length} onClick={()=>act(()=>read("/api/evolution/undo",{reason:"控制台一键撤回"}),"已撤回上一次修改","撤回未完成")}><Undo2 size={14}/>撤回上一次修改</button>
            </div>
            {!logs.length && !loading && !error && <div className="gc-blank">
              <GitPullRequest size={28}/><b>还没有修改记录</b>
              <span>提出想让 GameCraft 改进的功能，在执行前检查范围和风险。</span>
              <button className="gc-primary" onClick={()=>setTab("proposal")}>提出第一项修改</button>
            </div>}
            {logs.map((r,i)=><article key={r.snapshot_id+"-"+i}>
              <div className="gc-row"><strong>{r.title || "未命名修改"}</strong>{stateBadge(r.status)}</div>
              <small>{r.created_at ? new Date(r.created_at*1000).toLocaleString() : ""} · {r.executor || "本机"} · {r.touched_files?.length || 0} 个文件</small>
              {r.error && <div className="gc-error">{r.error}</div>}
              <div className="gc-row"><details><summary>快照详情</summary>{r.snapshot_id}<br/>{r.touched_files?.join(" · ")}</details>
              <button disabled={busy || !["applied","pending_verify","recovery_failed","partial_rollback"].includes(r.status)}
                onClick={()=>act(()=>read("/api/evolution/rollback",{snapshotId:r.snapshot_id,reason:"控制台手动回滚"}),"已撤回所选修改","恢复未完成")}>撤回此修改</button></div>
            </article>)}
            {!!status?.protectedPaths?.length && <details><summary>保护范围与当前快照</summary>
              <p>{status.activeSnapshotId || "暂无活动快照"} · {status.gitHead}</p>
              {status.protectedPaths.map(p=><div key={p}>{p}</div>)}</details>}
          </>}
          {tab==="proposal" && <>
            <label>想改进 GameCraft 的什么功能？
              <textarea rows={3} value={request} onChange={e=>setRequest(e.target.value)} placeholder="例如，让实机选中的角色在工作台中高亮显示"/>
            </label>
            <label>预计涉及的文件（选填，每行一个）
              <textarea rows={2} value={paths} onChange={e=>setPaths(e.target.value)}/>
            </label>
            <div className="gc-row"><small>此处创建的提案需要单独确认。</small><button className="gc-primary" disabled={busy || !request.trim()} onClick={submit}>生成提案</button></div>
            <strong>提案与执行进度</strong>
            {!proposals.length && <small>暂无提案。首次使用请先设置执行器授权。</small>}
            {proposals.map(p=><article key={p.proposal_id}>
              <div className="gc-row"><strong>{p.title}</strong>{stateBadge(p.status)}</div>
              <span>{p.request}</span><small>{p.tier==="major"?"重大修改":"轻量修改"} · {p.executor_id} · {p.reason}</small>
              {!!p.touched_files?.length && <small>{p.touched_files.join(" · ")}</small>}
              {p.stage && <small>执行阶段 · {p.stage}</small>}
              {p.error && <div className="gc-error">{p.error}</div>}
              {p.status==="pending_confirm" && <div className="gc-row">
                <button disabled={busy} onClick={()=>act(()=>read("/api/evolution/proposals/"+encodeURIComponent(p.proposal_id)+"/cancel",{}),"已取消提案")}>取消提案</button>
                <button disabled={busy || running} className="gc-primary" onClick={()=>act(()=>read("/api/evolution/proposals/"+encodeURIComponent(p.proposal_id)+"/confirm",{}),"已提交执行，请查看进度")}>确认执行</button>
              </div>}
            </article>)}
          </>}
          {tab==="overlays" && <>
            <small>样式只改变本机界面，可以随时停用。</small>
            <label>名称<input value={styleTitle} placeholder="例如，增大代码字号" onChange={e=>setStyleTitle(e.target.value)}/></label>
            <label>CSS 样式<textarea rows={4} spellCheck={false} placeholder=".btn { border-radius: 10px; }" value={css} onChange={e=>setCss(e.target.value)}/></label>
            <button className="gc-primary" disabled={busy || !css.trim() || !styleTitle.trim()} onClick={()=>act(async()=>{
              await read("/api/evolution/overlays",{id:"custom-"+Date.now().toString(36),kind:"css",title:styleTitle.trim(),content:css,enabled:true});
              setStyleTitle("");setCss("");
            },"已保存并启用样式")}>保存并启用</button>
            <strong>已保存的样式 · {overlays.length}</strong>
            {overlays.map(item=><article key={item.id} className="gc-row">
              <strong>{item.title || item.id}</strong>
              <button aria-pressed={item.enabled} disabled={busy} onClick={()=>act(()=>read("/api/evolution/overlays/"+encodeURIComponent(item.id)+"/toggle",{enabled:!item.enabled}),"样式已更新")}>{item.enabled?"停用":"启用"}</button>
              <button disabled={busy} onClick={()=>{if(window.confirm("删除此样式？"))void act(()=>read("/api/evolution/overlays/"+encodeURIComponent(item.id),undefined,"DELETE"),"样式已删除")}}>删除</button>
            </article>)}
          </>}
          {tab==="fleet" && (!auth ? <small>{loading?"正在检测本机执行器…":"未取得授权信息"}</small> : <>
            <div className="gc-row"><strong>允许自进化调用执行器</strong>
              <button disabled={busy} aria-pressed={auth.authorized} onClick={()=>updateAuth({authorized:!auth.authorized})}>{auth.authorized?"关闭授权":"开启授权"}</button></div>
            <label>其他入口的确认策略
              <select value={auth.policy} disabled={busy} onChange={e=>updateAuth({policy:e.target.value})}>
                <option value="confirm_all">所有修改均需确认</option><option value="tiered">分级确认，轻量修改可自动执行</option>
                {auth.policy==="autonomous" && <option value="autonomous">自动执行（当前配置）</option>}
              </select>
            </label>
            <small>{auth.allowedExecutors.length ? "仅允许勾选的执行器。取消最后一个勾选时会同时关闭总授权。" : "当前未限制执行器。勾选后，仅允许勾选的执行器。"}云端模型可能产生调用费用。</small>
            {fleet?.executors.map(ex=><article key={ex.id}>
              <div className="gc-row"><strong>{ex.name}</strong><small>{ex.available?"已检测":"不可用"}</small>
                <input type="checkbox" aria-label={"允许调用 "+ex.name} disabled={busy || (!ex.available && !auth.allowedExecutors.includes(ex.id))}
                  checked={auth.allowedExecutors.includes(ex.id)}
                  onChange={e=>{
                    const allowedExecutors=e.target.checked?[...auth.allowedExecutors,ex.id]:auth.allowedExecutors.filter(id=>id!==ex.id);
                    void updateAuth({allowedExecutors,...(!allowedExecutors.length ? {authorized:false} : {})});
                  }}/>
              </div><small>{ex.role} · {ex.id} {ex.version || ""}</small>
            </article>)}
          </>)}
          {tab==="upgrade" && <>
            <small>预览当前版本和上游分支的差异，核对本机修改后再合并。</small>
            <label>目标分支<input disabled={busy} value={targetRef} onChange={e=>{setTargetRef(e.target.value);setPlan(null);setUpgradeResult("")}}/></label>
            <button disabled={busy || !targetRef.trim()} onClick={()=>act(async()=>{
              setPlan(null);setUpgradeResult("");setPlan(await read("/api/evolution/base/plan",{targetRef:targetRef.trim()}));
            },"合并预览已更新")}>预览合并影响</button>
            {plan && <article>
              <b>本机提交 {plan.userCommits} · 上游提交 {plan.baseCommits}</b>
              <small>{plan.currentHead?.slice(0,10)} → {plan.targetHead?.slice(0,10)}</small>
              {plan.workingTreeDirty && <div className="gc-error">有未提交的修改，请先保存。</div>}
              <span>双方都修改的文件 · {plan.overlappingFiles?.length || 0}</span>
              {plan.overlappingFiles?.map(x=><small key={x}>{x}</small>)}
              <button className="gc-primary" disabled={busy || !plan.ok || plan.workingTreeDirty} onClick={()=>{
                if(window.confirm("将 "+targetRef+" 合并到本机版本？"))void act(async()=>{
                  setPlan(null);
                  const result=await read("/api/evolution/base/upgrade",{targetRef:targetRef.trim(),autoResolveConflicts:false});
                  setUpgradeResult(result.stage || "已合并");
                },"版本合并完成");
              }}>确认合并</button>
            </article>}
            {upgradeResult && <div className="gc-ok">合并完成 · {upgradeResult}</div>}
          </>}
        </div>
      </main>
    </div>
  </div>;
};
