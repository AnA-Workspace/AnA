"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Check, Circle, LoaderCircle, Minus, X } from "lucide-react";
import type { ChecklistItem, ChecklistStatus } from "@/lib/chat-rails";

const STATE_ICON: Record<ChecklistStatus, typeof Check> = {
  pending: Circle,
  running: LoaderCircle,
  completed: Check,
  failed: X,
  cancelled: Minus,
};

const STATE_LABEL: Record<ChecklistStatus, string> = {
  pending: "대기",
  running: "실행 중",
  completed: "완료",
  failed: "실패",
  cancelled: "취소됨",
};

/** Read-only checklist of the current lead plan's tasks, pinned to the right
 *  edge of the chat viewport. Nothing here changes a task; it only reflects the
 *  live plan, transcript history and durable coordinator rows. */
export function ChatTaskRail({ items }: { items: ChecklistItem[] }) {
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  const [pinned, setPinned] = useState(false);

  const open = hover || focus || pinned;
  useEffect(() => {
    if (!pinned) return;
    const close = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setPinned(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [pinned]);

  const count = (status: ChecklistStatus) => items.filter((item) => item.status === status).length;
  const summary = (["running", "pending", "completed", "failed", "cancelled"] as const)
    .map((status) => `${STATE_LABEL[status]} ${count(status)}`)
    .join(", ");
  const label = `작업 진행 상황 · 전체 ${items.length}개 (${summary})`;
  const shown = items.slice(0, 10);

  return (
    <div
      ref={root}
      data-slot="chat-task-rail"
      className="chat-rails__rail chat-rails__rail--right"
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) {
          event.stopPropagation();
          setPinned(false);
          setHover(false);
          trigger.current?.focus({ preventScroll: true });
          setFocus(false);
        }
      }}
      onPointerEnter={(event) => { if (event.pointerType === "mouse") setHover(true); }}
      onPointerLeave={(event) => { if (event.pointerType === "mouse") setHover(false); }}
      onFocus={(event) => {
        if (event.target.matches(":focus-visible")) setFocus(true);
      }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) {
          setFocus(false);
          setPinned(false);
        }
      }}
    >
      <button
        ref={trigger}
        type="button"
        aria-label={label}
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        className="chat-rails__trigger"
        onClick={() => setPinned((value) => !value)}
      >
        <span className="chat-rails__marks" aria-hidden="true">
          {shown.map((item) => {
            const Icon = STATE_ICON[item.status];
            return (
              <span key={item.id} className="chat-rails__mark" data-status={item.status}>
                <Icon />
              </span>
            );
          })}
        </span>
        <span className="chat-rails__count" aria-hidden="true">{items.length}</span>
      </button>
      {open ? (
        <section
          id={panelId}
          data-slot="chat-task-checklist"
          className="chat-rails__panel chat-rails__panel--right"
          aria-label="작업 진행 상황"
          tabIndex={0}
        >
          <p className="chat-rails__panel-head">
            <span className="chat-rails__panel-title">작업 진행 상황</span>
            <span className="chat-rails__panel-summary">{count("completed")}/{items.length} 완료</span>
          </p>
          <ul role="list" className="chat-rails__tasks">
            {items.map((item) => {
              const Icon = STATE_ICON[item.status];
              return (
                <li key={item.id} className="chat-rails__task" data-status={item.status}>
                  <span className="chat-rails__state" aria-hidden="true"><Icon /></span>
                  <span className="chat-rails__task-body">
                    <span className="chat-rails__task-title">{item.title}</span>
                    <span className="chat-rails__task-status">{item.label}</span>
                  </span>
                </li>
              );
            })}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
