export type WorkbenchTab = "entity" | "map" | "playable" | "workbench" | "vfx" | "multi" | "m4";
export type EditingSource = "demo" | "draft" | "studio" | "library";

export interface EditingContext {
  projectId: string;
  sessionId: string;
  editorId: WorkbenchTab;
  source: EditingSource;
  activeDraftId: string | null;
  draftVersionId: string | null;
  targetObjectId: string | null;
  revision: number;
}

export const STAGE_TABS: WorkbenchTab[] = ["workbench", "vfx", "entity"];

export type StageAgent = (action: string, payload: Record<string, any>) => Promise<Record<string, any>>;

export const viewActions = new Set([
  "camera",
  "wireframe",
  "sockets",
  "manual_panels",
  "manual_cmd",
  "split_live",
  "vfx_play",
  "vfx_speed",
  "vfx_backdrop",
  "vfx_on_prop",
  "model_select_part",
  "entity_jump",
  "gizmo",
]);
