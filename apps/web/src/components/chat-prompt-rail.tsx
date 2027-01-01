"use client";

import { useEffect, useRef, useState, type KeyboardEvent, type RefObject } from "react";
import { useMessageScroller } from "@/components/ui/message-scroller";
import type { ChatMessage } from "@/hooks/useChatSocket";
import type { PromptEntry } from "@/lib/chat-rails";

/** An index of the person's own prompts, pinned to the left edge of the chat
 *  viewport. Hover or keyboard focus shows the exact original wording (newlines
 *  included); activating an item moves the local transcript scroller to it. */
export function ChatPromptRail({
  prompts,
  viewportRef,
}: {
  prompts: PromptEntry[];
  viewportRef: RefObject<HTMLDivElement | null>;
}) {
  const { scrollToMessage } = useMessageScroller();
  const rootRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const touchRef = useRef(false);
  const [activeIndex, setActiveIndex] = useState<number | null>(null);
  const [focused, setFocused] = useState<ChatMessage | null>(null);
  const [previewMessage, setPreviewMessage] = useState<ChatMessage | null>(null);

  // The active mark follows the reader's position, whether they scrolled by
  // wheel, keyboard, touch, or clicked an index entry. Recompute on scroll and
  // while the transcript grows during streaming.
  useEffect(() => {
    const viewport = viewportRef.current;
    const content = viewport?.querySelector('[data-slot="message-scroller-content"]');
    if (!viewport || !content || prompts.length === 0) return;
    const newest = prompts[prompts.length - 1];
    const targets = viewport.querySelectorAll<HTMLElement>("[data-prompt-marker]");
    let frame = 0;
    const measure = () => {
      frame = 0;
      if (viewport.scrollTop > 0 && viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop <= 2) {
        setActiveIndex(newest.index);
        return;
      }
      const edge = viewport.getBoundingClientRect().top + Math.min(120, viewport.clientHeight * 0.25);
      let first = 0;
      let last = targets.length;
      while (first < last) {
        const middle = Math.floor((first + last) / 2);
        if (targets[middle].getBoundingClientRect().top <= edge) first = middle + 1;
        else last = middle;
      }
      setActiveIndex(prompts[Math.max(0, first - 1)].index);
    };
    const schedule = () => {
      if (!frame) frame = window.requestAnimationFrame(measure);
    };
    measure();
    viewport.addEventListener("scroll", schedule, { passive: true });
    const resize = new ResizeObserver(schedule);
    resize.observe(viewport);
    resize.observe(content);
    return () => {
      window.cancelAnimationFrame(frame);
      viewport.removeEventListener("scroll", schedule);
      resize.disconnect();
    };
  }, [prompts, viewportRef]);

  // Keep the active tick visible inside a long index without moving the
  // transcript's own scroll position.
  useEffect(() => {
    const list = listRef.current;
    if (!list || list.contains(document.activeElement) || activeIndex === null || list.scrollHeight <= list.clientHeight) return;
    const button = list.querySelector<HTMLElement>(`[data-prompt-index="${activeIndex}"]`);
    if (!button) return;
    const top = button.offsetTop;
    const bottom = top + button.offsetHeight;
    if (top < list.scrollTop) list.scrollTop = top - 8;
    else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight + 8;
  }, [activeIndex, focused]);

  useEffect(() => {
    if (!previewMessage) return;
    const dismiss = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setPreviewMessage(null);
    };
    document.addEventListener("pointerdown", dismiss);
    return () => document.removeEventListener("pointerdown", dismiss);
  }, [previewMessage]);

  if (!prompts.length) return null;

  const jump = (index: number) => {
    scrollToMessage(`m-${index}`, {
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
    });
    setActiveIndex(index);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape" && preview) {
      event.stopPropagation();
      closePreview();
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    const buttons = Array.from(listRef.current?.querySelectorAll<HTMLButtonElement>("[data-prompt-index]") ?? []);
    const current = buttons.indexOf(document.activeElement as HTMLButtonElement);
    if (current < 0) return;
    const next = event.key === "Home" ? 0
      : event.key === "End" ? buttons.length - 1
      : event.key === "ArrowDown" ? Math.min(buttons.length - 1, current + 1)
      : Math.max(0, current - 1);
    buttons[next]?.focus();
    event.preventDefault();
  };

  const previewOrdinal = prompts.findIndex((entry) => entry.message === previewMessage);
  const preview = prompts[previewOrdinal];
  const tabStop = prompts.find((entry) => entry.message === focused)
    ?? prompts.find((entry) => entry.index === activeIndex) ?? prompts[0];
  const closePreview = () => {
    if (preview && !listRef.current?.contains(document.activeElement) && rootRef.current?.contains(document.activeElement)) {
      listRef.current?.querySelector<HTMLButtonElement>(`[data-prompt-index="${preview.index}"]`)?.focus({ preventScroll: true });
    }
    setPreviewMessage(null);
  };

  return (
    <div
      ref={rootRef}
      data-slot="chat-prompt-rail"
      className="chat-rails__rail chat-rails__rail--left"
      onKeyDown={onKeyDown}
      onPointerLeave={(event) => {
        if (event.pointerType === "mouse" && !event.currentTarget.querySelector(":focus-visible")) setPreviewMessage(null);
      }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) {
          setFocused(null);
          setPreviewMessage(null);
        }
      }}
    >
      <nav ref={listRef} className="chat-rails__list" aria-label="내가 말한 내용 색인">
        {prompts.map(({ index, message }, ordinal) => {
          const isActive = activeIndex === index;
          return (
            <button
              key={index}
              type="button"
              data-prompt-index={index}
              data-active={isActive ? "" : undefined}
              aria-current={isActive ? "location" : undefined}
              aria-label={`내 요청 ${ordinal + 1}: ${message.text}`}
              tabIndex={tabStop.index === index ? 0 : -1}
              className="chat-rails__tick-button"
              onPointerDown={(event) => { touchRef.current = event.pointerType === "touch"; }}
              onPointerMove={(event) => {
                if (event.pointerType === "mouse") setPreviewMessage(message);
              }}
              onFocus={(event) => {
                setFocused(message);
                if (event.currentTarget.matches(":focus-visible")) setPreviewMessage(message);
              }}
              onClick={(event) => {
                if (event.detail !== 0 && touchRef.current && previewMessage !== message) {
                  setPreviewMessage(message);
                  return;
                }
                jump(index);
                if (touchRef.current || event.detail === 0) closePreview();
              }}
            >
              <span className="chat-rails__tick" aria-hidden="true" />
            </button>
          );
        })}
      </nav>
      {preview ? (
        <div
          data-slot="chat-prompt-preview"
          data-prompt-index={preview.index}
          className="chat-rails__panel chat-rails__panel--left"
          role="group"
          aria-label="요청 원문"
        >
          <div className="chat-rails__panel-head">
            <span className="chat-rails__panel-title">내 요청 {previewOrdinal + 1}</span>
            <button
              type="button"
              className="chat-rails__panel-action"
              onClick={() => { jump(preview.index); closePreview(); }}
            >
              이동
            </button>
          </div>
          <p className="chat-rails__prompt-text">{preview.message.text}</p>
        </div>
      ) : null}
    </div>
  );
}
