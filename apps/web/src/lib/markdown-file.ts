/** Image addresses in a markdown file are relative to that file, as on GitHub,
 *  and a leading slash means the workspace root. */
export function markdownImageSource(source: string, path: string, fileUrl: (path: string) => string): string | undefined {
  if (/^(?:https?:)?\/\//i.test(source)) return source;
  if (/^[a-z][a-z\d+.-]*:/i.test(source)) return undefined;
  try {
    const base = `http://workspace.invalid/${path.split("/").map(encodeURIComponent).join("/")}`;
    return fileUrl(decodeURIComponent(new URL(source, base).pathname.slice(1)));
  } catch {
    return undefined;
  }
}

export function markdownImageSourceSet(sourceSet: string, path: string, fileUrl: (path: string) => string): string | undefined {
  return sourceSet.split(/,\s+/).flatMap((candidate) => {
    const [source, ...size] = candidate.trim().split(/\s+/);
    const resolved = source && markdownImageSource(source, path, fileUrl);
    return resolved ? [[resolved, ...size].join(" ")] : [];
  }).join(", ") || undefined;
}
