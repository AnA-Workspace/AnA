"use client";

import { memo, useMemo, type ComponentProps, type MouseEvent } from "react";
import { useTheme } from "next-themes";
import ReactMarkdown, { type Components, type Options } from "react-markdown";
import rehypeRaw from "rehype-raw";
import rehypeSanitize, { defaultSchema } from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import { CodeBlock, MarkdownLink } from "@/components/markdown";
import { workspaceFilePreviewUrl } from "@/lib/api";
import { markdownImageSource, markdownImageSourceSet } from "@/lib/markdown-file";

const ID_PREFIX = "user-content-";

// The default schema is GitHub's allowlist. Sanitizing has to stay last: it is
// what makes the parsed HTML safe to render.
const rehypePlugins: Options["rehypePlugins"] = [rehypeRaw, [rehypeSanitize, {
  ...defaultSchema,
  clobberPrefix: ID_PREFIX,
  // Only task lists get a checkbox; other inputs are dropped.
  ancestors: { ...defaultSchema.ancestors, input: ["li"] },
  // These go with their contents instead of leaving their source as text.
  strip: ["script", "style", "iframe", "object", "svg", "math", "noscript", "textarea", "select"],
}]];
// The sanitizer prefixes every id, footnotes included.
const remarkRehypeOptions = { clobberPrefix: "" };

function goToAnchor(event: MouseEvent<HTMLAnchorElement>, href: string) {
  event.preventDefault();
  let anchor = href.slice(1);
  try { anchor = decodeURIComponent(anchor); } catch { /* A literal percent sign. */ }
  const root = event.currentTarget.closest(".markdown-file");
  if (!root || !anchor) return;
  const target = [...root.querySelectorAll<HTMLElement>("[id], [name]")]
    .find((node) => [node.id, node.getAttribute("name")].includes(ID_PREFIX + anchor))
    ?? [...root.querySelectorAll<HTMLElement>("h1, h2, h3, h4, h5, h6")].find((node) =>
      node.textContent.trim().toLowerCase().replace(/[^\p{L}\p{M}\p{N}\s_-]/gu, "").replace(/\s/g, "-") === anchor.toLowerCase());
  if (!target) return;
  for (let parent = target.closest("details"); parent; parent = parent.parentElement?.closest("details") ?? null) parent.open = true;
  target.scrollIntoView({ block: "start" });
  if (target.tabIndex < 0) target.tabIndex = -1;
  target.focus({ preventScroll: true });
}

/** Follows the app's theme, which can differ from the system's. */
function ThemedSource({ media, ...props }: ComponentProps<"source">) {
  const { resolvedTheme } = useTheme();
  return <source {...props} media={media?.replace(/\(\s*prefers-color-scheme\s*:\s*(dark|light)\s*\)/gi, (_, scheme: string) =>
    scheme.toLowerCase() === resolvedTheme ? "(min-width: 0px)" : "(max-width: 0px)")} />;
}

function withoutNode<T extends { node?: unknown }>(props: T): Omit<T, "node"> {
  const rest = { ...props };
  delete rest.node;
  return rest;
}

function tableProps<T extends { node?: unknown }>(props: T) {
  const rest = withoutNode(props);
  // HAST calls this vAlign; React only accepts the HTML spelling, valign.
  if ("vAlign" in rest) {
    Object.assign(rest, { valign: rest.vAlign });
    delete rest.vAlign;
  }
  return rest;
}

/** A markdown file, with the HTML GitHub would render in it.
 *
 *  Separate from `Markdown`, which shows agent output and keeps HTML as text. */
export const MarkdownFile = memo(function MarkdownFile({ workspaceId, path, children }: {
  workspaceId: string; path: string; children: string;
}) {
  // Stable component types, so a render does not reset an opened <details>.
  const components = useMemo<Components>(() => {
    const fileUrl = (file: string) => workspaceFilePreviewUrl(workspaceId, file);
    return {
      pre: CodeBlock,
      a: ({ href, ...rest }) => {
        const props = withoutNode(rest);
        if (!href) return <a {...props} />;
        if (href.startsWith("#")) return <a {...props} href={href} onClick={(event) => goToAnchor(event, href)} />;
        return <MarkdownLink {...props} href={href} />;
      },
      img: ({ src, alt, width, height, ...rest }) => {
        const props = withoutNode(rest);
        // The CSS reset sets `height: auto`, which beats the height attribute.
        const style = Number(height) > 0
          ? Number(width) > 0 ? { aspectRatio: `${width} / ${height}` } : { height: Number(height), objectFit: "contain" as const }
          : undefined;
        return (
          // eslint-disable-next-line @next/next/no-img-element -- Sources come from the file at runtime.
          <img {...props} src={typeof src === "string" && src ? markdownImageSource(src, path, fileUrl) : undefined}
            alt={alt ?? ""} width={width} height={height} style={style} referrerPolicy="no-referrer" />
        );
      },
      source: ({ srcSet, media, width, height }) => (
        <ThemedSource srcSet={srcSet && markdownImageSourceSet(srcSet, path, fileUrl)} media={media} width={width} height={height} />
      ),
      table: (props) => (
        <div role="region" aria-label="표" tabIndex={0} className="max-w-full overflow-x-auto rounded-md focus-visible:outline-2 focus-visible:outline-ring">
          <table {...tableProps(props)} />
        </div>
      ),
      thead: (props) => <thead {...tableProps(props)} />,
      tbody: (props) => <tbody {...tableProps(props)} />,
      tfoot: (props) => <tfoot {...tableProps(props)} />,
      tr: (props) => <tr {...tableProps(props)} />,
      th: (props) => <th {...tableProps(props)} />,
      td: (props) => <td {...tableProps(props)} />,
    };
  }, [workspaceId, path]);
  return (
    <div className="markdown-file min-w-0 text-base leading-[1.7] wrap-anywhere">
      <ReactMarkdown remarkPlugins={[remarkGfm]} remarkRehypeOptions={remarkRehypeOptions} rehypePlugins={rehypePlugins} components={components}>
        {children}
      </ReactMarkdown>
    </div>
  );
});
