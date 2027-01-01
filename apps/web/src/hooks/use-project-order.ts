"use client";

import { useSyncExternalStore } from "react";
import { PROJECT_ORDER_KEY, readProjectOrder } from "@/lib/project-order";

const listeners = new Set<() => void>();
let memory: string | null = null;
let storageUnavailable = false;

function snapshot() {
  if (storageUnavailable) return memory;
  try {
    return window.localStorage.getItem(PROJECT_ORDER_KEY);
  } catch {
    return memory;
  }
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (event.key === PROJECT_ORDER_KEY || event.key === null) listener();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

function save(order: string[]) {
  memory = JSON.stringify(order);
  try {
    window.localStorage.setItem(PROJECT_ORDER_KEY, memory);
    storageUnavailable = false;
  } catch {
    storageUnavailable = true;
  }
  for (const listener of listeners) listener();
  return !storageUnavailable;
}

export function useProjectOrder() {
  const raw = useSyncExternalStore(subscribe, snapshot, () => null);
  return { order: readProjectOrder(raw), save };
}
