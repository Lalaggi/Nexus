import { memo, useEffect, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeHighlight from 'rehype-highlight';
import rehypeKatex from 'rehype-katex';
import { Check, Copy } from 'lucide-react';
import { fileTargetFromHref, type FileTarget } from '../api';
import { copyText } from '../clipboard';
import { openExternal } from '../server';
import { normalizeMathDelimiters } from '../mathDelimiters';
import { recordRender } from '../perf';

function hastText(node: any): string {
  if (!node) return '';
  if (typeof node.value === 'string') return node.value;
  const children = node.children ?? [];
  return children.map(hastText).join('');
}

/**
 * react-markdown's default transform only permits http(s), mailto and a few
 * other schemes, so it silently drops the file:// links the model produces.
 * Allow file:// explicitly but keep everything else on the same safe list.
 */
const SAFE_PROTOCOL = /^(https?|ircs?|mailto|xmpp|file)$/i;

function safeUrlTransform(value: string): string {
  const colon = value.indexOf(':');
  const questionMark = value.indexOf('?');
  const numberSign = value.indexOf('#');
  const slash = value.indexOf('/');
  if (
    colon === -1 ||
    (slash !== -1 && colon > slash) ||
    (questionMark !== -1 && colon > questionMark) ||
    (numberSign !== -1 && colon > numberSign) ||
    SAFE_PROTOCOL.test(value.slice(0, colon))
  ) {
    return value;
  }
  return '';
}

function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'error'>('idle');
  const timer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timer.current) window.clearTimeout(timer.current);
    },
    []
  );

  const copy = async () => {
    const ok = await copyText(text);
    setState(ok ? 'copied' : 'error');
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setState('idle'), 1600);
  };

  return (
    <button
      type="button"
      className="code-copy"
      aria-label={state === 'error' ? 'Copy failed' : 'Copy code'}
      onClick={copy}
    >
      {state === 'copied' ? <Check size={14} /> : <Copy size={14} />}
      <span>{state === 'copied' ? 'Copied' : state === 'error' ? 'Copy failed' : 'Copy'}</span>
    </button>
  );
}

interface MarkdownProps {
  content: string;
  onOpenFile?: (file: FileTarget) => void;
}

/** Detect numbered citation links: [!1](url), [!2](url), etc. */
function isCitationLink(href: string | undefined, children: ReactNode): boolean {
  if (!href) return false;
  if (typeof children === 'string') return /^!\d+$/.test(children.trim());
  if (Array.isArray(children)) {
    return children.every((c) => typeof c === 'string' && /^!\d+$/.test(c.trim()));
  }
  return false;
}

function Markdown({ content, onOpenFile }: MarkdownProps) {
  recordRender('Markdown');
  const source = normalizeMathDelimiters(content);
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[
          [rehypeHighlight, { detect: true, ignoreMissing: true }],
          [rehypeKatex, { throwOnError: false, strict: false, errorColor: '#ffb4ab' }],
        ]}
        urlTransform={safeUrlTransform}
        components={{
          a({ href, children, ...props }) {
            // Footnote anchor links (e.g. #user-content-fn-1) are same-page
            // anchors that react-markdown generates for [^1] footnotes. They
            // are not real URLs, so render them as plain text instead of
            // trying to open them externally.
            if (href?.startsWith('#')) {
              return <span>{children}</span>;
            }
            const citation = isCitationLink(href, children);
            const target = href ? fileTargetFromHref(href) : null;
            if (target) {
              return (
                <a
                  {...props}
                  href={target.url}
                  className="file-link"
                  onClick={(event) => {
                    if (onOpenFile) {
                      event.preventDefault();
                      onOpenFile(target);
                    }
                  }}
                >
                  {children}
                </a>
              );
            }
            if (href?.startsWith('file:')) {
              // A file link outside the outputs/uploads roots: show it as text
              // rather than letting the browser navigate to a dead file URL.
              return <span className="file-link-unavailable">{children}</span>;
            }
            if (citation) {
              const citeNum =
                typeof children === 'string'
                  ? children
                  : Array.isArray(children)
                    ? children[0]
                    : '';
              const number = citeNum.replace(/^!/, '');
              return (
                <a
                  {...props}
                  href={href}
                  className="citation-bubble"
                  data-cite={citeNum}
                  onClick={(event) => {
                    event.preventDefault();
                    void openExternal(href ?? '');
                  }}
                >
                  {number}
                </a>
              );
            }
            return (
              <a
                {...props}
                href={href}
                onClick={(event) => {
                  event.preventDefault();
                  void openExternal(href ?? '');
                }}
              >
                {children}
              </a>
            );
          },
          pre({ node, children }) {
            const element: any = node;
            const text = hastText(element);
            const codeNode = element?.children?.find((child: any) => child.tagName === 'code');
            const classes = codeNode?.properties?.className ?? [];
            const languageClass = Array.isArray(classes)
              ? classes.find((c: any) => String(c).startsWith('language-'))
              : null;
            const language = languageClass ? String(languageClass).replace('language-', '') : '';
            return (
              <div className="code-block" data-gesture-ignore="true">
                <div className="code-head">
                  <span>{language || 'code'}</span>
                  <CopyButton text={text} />
                </div>
                <pre>{children}</pre>
              </div>
            );
          },
          table({ children }) {
            return (
              <div className="table-wrap">
                <table>{children}</table>
              </div>
            );
          },
          img({ src, alt }) {
            const target = typeof src === 'string' ? fileTargetFromHref(src) : null;
            const source = target ? target.url : src;
            return (
              <a
                href={source}
                onClick={(event) => {
                  event.preventDefault();
                  void openExternal(source ?? '');
                }}
              >
                <img src={source} alt={alt ?? ''} loading="lazy" />
              </a>
            );
          },
        }}
      >
        {source}
      </ReactMarkdown>
    </div>
  );
}

// Memoised: parsing (react-markdown + highlight + KaTeX) is the expensive
// part of rendering a message, and the same content string arrives on every
// parent re-render (e.g. per composer keystroke). Bail out when content and
// the file-open handler are unchanged; streaming still re-renders because
// its content changes per token.
export default memo(Markdown);

export function InlineMarkdown({ children }: { children: ReactNode }) {
  return <div className="markdown inline">{children}</div>;
}
