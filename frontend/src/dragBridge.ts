/**
 * Cross-pane drag-and-drop bridge (Canvas / Spatial / FileExplorer -> ChatPane).
 * Works reliably in both native HTML5 drag AND custom 2D canvas pointer drag on
 * Windows EdgeWebView2 & macOS WebKit (pywebview).
 */

import type React from "react";

export const DREAMCRAFT_DRAG_MIME = "application/x-dreamcraft-item";

export interface DreamcraftDragItem {
  path: string;
  name: string;
  kind: "image" | "model" | "file" | "snapshot";
  projectId?: string;
  snapshotId?: string;
  previewUrl?: string;
}

let activeDragItem: DreamcraftDragItem | null = null;

if (typeof window !== "undefined") {
  window.addEventListener("dragend", () => {
    activeDragItem = null;
  });
}

export function setActiveDragItem(item: DreamcraftDragItem | null) {
  activeDragItem = item;
}

export function getActiveDragItem(): DreamcraftDragItem | null {
  return activeDragItem;
}

export function startNativeCanvasDrag(e: React.DragEvent, item: DreamcraftDragItem) {
  setActiveDragItem(item);
  try {
    e.dataTransfer.effectAllowed = "copy";
    e.dataTransfer.setData(DREAMCRAFT_DRAG_MIME, JSON.stringify(item));
    e.dataTransfer.setData("text/plain", item.path);
  } catch {}
}

export function readNativeCanvasDrag(e: React.DragEvent): DreamcraftDragItem | null {
  try {
    const raw = e.dataTransfer?.getData(DREAMCRAFT_DRAG_MIME);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed.path === "string") return parsed as DreamcraftDragItem;
    }
  } catch {}
  if (e.dataTransfer?.files && e.dataTransfer.files.length > 0) {
    return null;
  }
  return activeDragItem;
}

export const POINTER_DRAG_CHAT_EVENT = "dreamcraft:pointer-drag-chat";
export const POINTER_DROP_CHAT_EVENT = "dreamcraft:pointer-drop-chat";

export function notifyPointerDragChat(item: DreamcraftDragItem | null) {
  window.dispatchEvent(new CustomEvent(POINTER_DRAG_CHAT_EVENT, { detail: item }));
}

export function notifyPointerDropChat(item: DreamcraftDragItem) {
  window.dispatchEvent(new CustomEvent(POINTER_DROP_CHAT_EVENT, { detail: item }));
}

export function isPointOverChatPane(clientX: number, clientY: number): boolean {
  const el = document.querySelector(".chat-pane");
  if (!el) return false;
  const r = el.getBoundingClientRect();
  return clientX >= r.left && clientX <= r.right && clientY >= r.top && clientY <= r.bottom;
}
