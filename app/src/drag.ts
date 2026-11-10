// drags built on pointer events. a native drag takes focus from the app and stops every pointer
// event until it ends, which would leave drags out of the recording.

import { h } from "./dom.js";
import { box, log } from "./log.js";

const DRAG_THRESHOLD = 5;
const GHOST_OFFSET = 12;

export interface DragOptions {
  label(): string;
  begin?(): void;
  detail?(): object;
  drop(target: HTMLElement | null): void;
}

function dropTarget(event: PointerEvent): HTMLElement | null {
  return document.elementFromPoint(event.clientX, event.clientY)?.closest<HTMLElement>("[data-drop]") ?? null;
}

// starts tracking a press, which becomes a drag once it has moved far enough. returns nothing, and
// a press that never moves stays a plain click.
export function pointerDrag(event: PointerEvent, options: DragOptions): void {
  const el = event.currentTarget as HTMLElement;
  const { clientX: startX, clientY: startY, pointerId } = event;
  let ghost: HTMLElement | null = null;
  el.setPointerCapture(pointerId);
  const start = () => {
    options.begin?.();
    log("drag_start", { ...options.detail?.(), rect: box(el) });
    const made = h("div", { class: "drag-ghost" }, options.label());
    document.body.append(made);
    return made;
  };
  const move = (e: PointerEvent) => {
    if (!ghost && Math.hypot(e.clientX - startX, e.clientY - startY) < DRAG_THRESHOLD) return;
    ghost ??= start();
    Object.assign(ghost.style, { left: `${e.clientX + GHOST_OFFSET}px`, top: `${e.clientY + GHOST_OFFSET}px` });
  };
  const up = (e: PointerEvent) => {
    el.removeEventListener("pointermove", move);
    el.removeEventListener("pointerup", up);
    if (!ghost) return;
    ghost.remove();
    const target = dropTarget(e);
    log("drop", { ...options.detail?.(), to: target?.dataset.drop, x: e.clientX, y: e.clientY, rect: target ? box(target) : undefined });
    options.drop(target);
  };
  el.addEventListener("pointermove", move);
  el.addEventListener("pointerup", up);
}
