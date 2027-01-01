export const PROJECT_ORDER_KEY = "ana:project-order:v1";
export const PROJECT_ORDER_MIME = "application/x-ana-project-order";

export function readProjectOrder(raw: string | null): string[] {
  try {
    const value: unknown = JSON.parse(raw ?? "null");
    return Array.isArray(value)
      ? [...new Set(value.filter((id): id is string => typeof id === "string"))]
      : [];
  } catch {
    return [];
  }
}

/** Unknown projects join at the end; missing projects never enter the list. */
export function reconcileProjectOrder(saved: readonly string[], current: readonly string[]): string[] {
  const available = new Set(current);
  return [...new Set([...saved.filter((id) => available.has(id)), ...current])];
}

/** Move only visible slots. Hidden projects and the other archive group stay put. */
export function moveVisibleProject(
  order: readonly string[], visible: readonly string[], id: string, destination: number,
): string[] {
  const members = new Set(visible);
  const slots = order.filter((item) => members.has(item));
  const source = slots.indexOf(id);
  if (source < 0 || destination < 0 || destination >= slots.length) return [...order];
  slots.splice(source, 1);
  slots.splice(destination, 0, id);
  let index = 0;
  return order.map((item) => members.has(item) ? slots[index++] : item);
}

/** Insert `id` next to `target` within visible slots only. */
export function placeVisibleProject(
  order: readonly string[], visible: readonly string[], id: string, target: string, after: boolean,
): string[] {
  const slots = visible.filter((item) => order.includes(item));
  const from = slots.indexOf(id);
  const to = slots.indexOf(target);
  if (from < 0 || to < 0 || from === to) return [...order];
  const insertAt = to + (after ? 1 : 0);
  return moveVisibleProject(order, visible, id, insertAt - (from < insertAt ? 1 : 0));
}
