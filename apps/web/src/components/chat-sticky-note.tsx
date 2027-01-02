"use client";

import { useEffect, useId, useRef, useState } from "react";
import { StickyNoteIcon, XIcon } from "lucide-react";
import styles from "./chat-sticky-note.module.css";

/** Mount with a session key: neither drafts nor open state follow a tab switch. */
export function ChatStickyNote({ sessionId }: { sessionId: string }) {
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const loaded = useRef(false);
  const suppressFocus = useRef(false);
  const leaveTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [hover, setHover] = useState(false);
  const [focused, setFocused] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [text, setText] = useState("");
  const [storageFailed, setStorageFailed] = useState(false);
  const id = useId();
  const storageKey = `ana:chat-note:${encodeURIComponent(sessionId)}`;
  const open = hover || focused || pinned;

  // Read only on interaction, after hydration. Save synchronously on input so
  // switching conversations or immediately reloading cannot drop a last edit.
  const load = () => {
    if (loaded.current) return;
    loaded.current = true;
    try { setText(localStorage.getItem(storageKey) ?? ""); }
    catch { setStorageFailed(true); }
  };
  const close = () => {
    clearTimeout(leaveTimer.current);
    setHover(false);
    setFocused(false);
    setPinned(false);
  };
  const closeToTrigger = () => {
    close();
    suppressFocus.current = true;
    trigger.current?.focus({ preventScroll: true });
    suppressFocus.current = false;
  };

  useEffect(() => () => clearTimeout(leaveTimer.current), []);
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (root.current?.contains(event.target as Node)) return;
      // A click on non-focusable transcript text must also release the editor.
      if (root.current?.contains(document.activeElement)) {
        (document.activeElement as HTMLElement).blur();
      }
      clearTimeout(leaveTimer.current);
      setHover(false);
      setFocused(false);
      setPinned(false);
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  return (
    <div className={styles.host}>
      <div
        ref={root}
        data-slot="chat-sticky-note"
        data-open={open ? "" : undefined}
        className={styles.note}
        onPointerEnter={(event) => {
          if (event.pointerType !== "mouse") return;
          clearTimeout(leaveTimer.current);
          load();
          setHover(true);
        }}
        onPointerLeave={(event) => {
          if (event.pointerType === "mouse") leaveTimer.current = setTimeout(() => setHover(false), 120);
        }}
        onFocus={(event) => {
          if (suppressFocus.current) return;
          if (event.target instanceof HTMLTextAreaElement || event.target.matches(":focus-visible")) {
            load();
            setFocused(true);
          }
        }}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) {
            setFocused(false);
            setPinned(false);
          }
        }}
        onKeyDown={(event) => {
          // Keep note keystrokes, including Enter, away from chat shortcuts.
          event.stopPropagation();
          if (event.key !== "Escape" || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
          event.preventDefault();
          closeToTrigger();
        }}
      >
        <div className={styles.header}>
          <button
            ref={trigger}
            type="button"
            className={styles.trigger}
            aria-label="대화 메모"
            aria-expanded={open}
            aria-controls={id}
            onClick={() => {
              if (pinned) { closeToTrigger(); return; }
              load();
              setPinned(true);
            }}
          >
            <StickyNoteIcon size={18} aria-hidden="true" />
            <span className={styles.title} aria-hidden="true">메모</span>
          </button>
          <button type="button" className={styles.close} aria-label="메모 닫기" onClick={closeToTrigger} inert={!open}>
            <XIcon size={16} aria-hidden="true" />
          </button>
        </div>
        <div id={id} className={styles.body} inert={!open} aria-hidden={!open}>
          {open && <textarea
            className={styles.editor}
            aria-label="대화 메모 내용"
            aria-describedby={`${id}-storage`}
            placeholder="메모를 남겨 두세요"
            spellCheck={false}
            value={text}
            onChange={(event) => {
              const value = event.target.value;
              setText(value);
              try {
                if (value) localStorage.setItem(storageKey, value);
                else localStorage.removeItem(storageKey);
                setStorageFailed(false);
              } catch { setStorageFailed(true); }
            }}
          />}
          <p id={`${id}-storage`} className={styles.storage} role={storageFailed ? "status" : undefined}>
            {storageFailed ? "브라우저에 저장할 수 없습니다. 닫기 전에 복사해 주세요." : "이 브라우저에 자동 저장"}
          </p>
        </div>
      </div>
    </div>
  );
}
