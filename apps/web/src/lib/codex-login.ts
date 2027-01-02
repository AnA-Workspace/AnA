/** Where `codex login --device-auth` sends people. The address arrives from the
 *  server, which read it from CLI output, so the screen checks it again before
 *  turning it into a link someone types a login code into. */
const TRUSTED_HOSTS = ["openai.com", "chatgpt.com"];

export function trustedVerificationUrl(value: string): string | null {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || url.port || url.username || url.password) return null;
  return TRUSTED_HOSTS.some((host) => url.hostname === host || url.hostname.endsWith(`.${host}`))
    ? url.href
    : null;
}

/** The server's `detail` when it is a sentence written for this screen.
 *  Anything else (a proxy's HTML, a validation dump, CLI output) is replaced. */
export function safeMessage(detail: string | null | undefined, fallback: string): string {
  const text = detail?.trim() ?? "";
  const written = /[가-힣]/.test(text) && text.length <= 200 && !/^[[{<]|[\r\n\u001b]/.test(text);
  return written ? text : fallback;
}

export function remainingLabel(ms: number): string {
  const seconds = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
