import { getAuthHeaders } from "./api";

export type ProgressStatus = "pending" | "in_progress" | "verified" | "blocked" | "dropped";
export type ProgressPriority = "P0" | "P1" | "P2";

export interface ProgressEvidence {
  evidenceId?: string;
  testCommand?: string;
  artifactPath?: string;
  verifiedLevel?: string;
  operationId?: string;
}

export interface ProgressFeature {
  id: string;
  title: string;
  category?: string;
  priority: ProgressPriority;
  status: ProgressStatus;
  dependsOn?: string[];
  acceptanceCriteria?: string[];
  evidence?: ProgressEvidence | null;
  note?: string;
  updatedAt?: string;
}

export interface ProgressCounts {
  total: number;
  verified: number;
  in_progress: number;
  pending: number;
  blocked: number;
  dropped: number;
}

export interface ProgressLedgerResponse {
  ok: boolean;
  projectId: string;
  goal?: string;
  versionId?: string;
  revision?: number;
  updatedAt?: string;
  counts: ProgressCounts;
  nextReadyFeatureIds: string[];
  features: ProgressFeature[];
  ledgerPath?: string;
  markdownPath?: string;
  error?: string;
  code?: string;
}

export interface ProgressPlanFeatureInput {
  id: string;
  title: string;
  category?: string;
  priority?: ProgressPriority;
  dependsOn?: string[];
  acceptanceCriteria?: string[];
  note?: string;
}

export interface ProgressPlanPayload {
  project_id: string;
  goal?: string;
  features: ProgressPlanFeatureInput[];
  baseVersion?: string;
  replace?: boolean;
}

export interface ProgressUpdatePayload {
  project_id: string;
  featureId: string;
  status: ProgressStatus;
  baseVersion?: string;
  evidence?: ProgressEvidence;
  note?: string;
  allowUnmetDependencies?: boolean;
}

export interface ProgressMutationResponse extends Partial<ProgressLedgerResponse> {
  ok: boolean;
  error?: string;
  code?: string;
  feature?: ProgressFeature;
}

export type ExternalMcpTransport = "stdio" | "http";
export type ExternalMcpScope = "project" | "global";

export interface ExternalMcpServer {
  serverId: string;
  transport: ExternalMcpTransport;
  source: ExternalMcpScope | "ctx" | string;
  enabled: boolean;
  allowWrites: boolean;
  timeoutSec: number;
  description?: string;
  command?: string;
  args?: string[];
  cwd?: string;
  url?: string;
  envKeys?: string[];
  headerKeys?: string[];
  hasSecrets?: boolean;
  allowedTools?: string[];
  deniedTools?: string[];
}

export interface ExternalMcpServersResponse {
  ok: boolean;
  projectId?: string;
  servers: ExternalMcpServer[];
  error?: string;
}

export interface ExternalMcpUpsertPayload {
  project_id?: string;
  scope: ExternalMcpScope;
  serverId: string;
  transport: ExternalMcpTransport;
  enabled?: boolean;
  allowWrites?: boolean;
  timeoutSec?: number;
  description?: string;
  command?: string;
  args?: string[];
  cwd?: string;
  env?: Record<string, string>;
  url?: string;
  headers?: Record<string, string>;
  allowedTools?: string[];
  deniedTools?: string[];
  removeEnvKeys?: string[];
  removeHeaderKeys?: string[];
  preserveExistingSecrets?: boolean;
}

export interface ExternalMcpUpsertResponse {
  ok: boolean;
  server?: ExternalMcpServer;
  error?: string;
  code?: string;
}

export interface ExternalMcpDeleteResponse {
  ok: boolean;
  serverId?: string;
  error?: string;
  code?: string;
}

export interface ExternalMcpToolInfo {
  serverId: string;
  name: string;
  description?: string;
  annotations?: {
    readOnly?: boolean;
    destructive?: boolean;
  };
  writeAllowed?: boolean;
}

export interface ExternalMcpProbeResponse {
  ok: boolean;
  serverId: string;
  tools?: ExternalMcpToolInfo[];
  error?: string;
}

export interface Stage2ApiError extends Error {
  status?: number;
  code?: string;
  body?: unknown;
}

async function stage2Req<T>(url: string, init?: RequestInit): Promise<T> {
  const hasBody = init?.body !== undefined;
  const headers = getAuthHeaders({
    ...(hasBody ? { "Content-Type": "application/json" } : {}),
    ...((init?.headers as Record<string, string>) || {}),
  });
  const res = await fetch(url, {
    ...init,
    headers,
  });
  let body: any = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  if (!res.ok) {
    const err = new Error(body?.detail || body?.error || `HTTP ${res.status}`) as Stage2ApiError;
    err.status = res.status;
    err.code = body?.code;
    err.body = body;
    throw err;
  }
  return body as T;
}

export const stage2Api = {
  getProgress: (projectId: string, status?: string): Promise<ProgressLedgerResponse> => {
    const params = new URLSearchParams();
    params.set("project_id", projectId);
    if (status && status !== "all") params.set("status", status);
    return stage2Req<ProgressLedgerResponse>(`/api/stage2/progress?${params.toString()}`);
  },

  planProgress: (payload: ProgressPlanPayload): Promise<ProgressMutationResponse> =>
    stage2Req<ProgressMutationResponse>("/api/stage2/progress/plan", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updateProgress: (payload: ProgressUpdatePayload): Promise<ProgressMutationResponse> =>
    stage2Req<ProgressMutationResponse>("/api/stage2/progress/update", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getMcpServers: (projectId?: string): Promise<ExternalMcpServersResponse> => {
    const params = new URLSearchParams();
    if (projectId) params.set("project_id", projectId);
    const qs = params.toString();
    return stage2Req<ExternalMcpServersResponse>(`/api/stage2/mcp-servers${qs ? `?${qs}` : ""}`);
  },

  upsertMcpServer: (payload: ExternalMcpUpsertPayload): Promise<ExternalMcpUpsertResponse> =>
    stage2Req<ExternalMcpUpsertResponse>("/api/stage2/mcp-servers/upsert", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  deleteMcpServer: (
    serverId: string,
    scope: ExternalMcpScope,
    projectId?: string
  ): Promise<ExternalMcpDeleteResponse> => {
    const params = new URLSearchParams();
    params.set("scope", scope);
    if (projectId) params.set("project_id", projectId);
    return stage2Req<ExternalMcpDeleteResponse>(
      `/api/stage2/mcp-servers/${encodeURIComponent(serverId)}?${params.toString()}`,
      { method: "DELETE" }
    );
  },

  probeMcpServerTools: (
    serverId: string,
    payload?: { project_id?: string; refresh?: boolean }
  ): Promise<ExternalMcpProbeResponse> =>
    stage2Req<ExternalMcpProbeResponse>(
      `/api/stage2/mcp-servers/${encodeURIComponent(serverId)}/tools`,
      {
        method: "POST",
        body: JSON.stringify({ refresh: true, ...(payload || {}) }),
      }
    ),
};
