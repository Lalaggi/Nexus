/**
 * LaTeX delimiter normalisation for the Markdown renderer.
 *
 * Models emit inline/display maths with three delimiter styles: `$…$`,
 * `$$…$$`, `\(…\)` and `\[…\]`. remark-math only understands the dollar
 * forms, so the backslash forms are rewritten here before parsing.
 *
 * Fenced code blocks and inline code spans are copied verbatim: shell
 * snippets and regexes legitimately contain `\(` or `\[`, and rewriting them
 * would corrupt the code the user wants to copy.
 */

/** Return `true` when `source` starts with a fenced code block opener at `i`. */
function fenceAt(source: string, i: number): string {
  if (source.startsWith('```', i)) return '```';
  if (source.startsWith('~~~', i)) return '~~~';
  return '';
}

/**
 * `$5 and $10` is prose about money, but remark-math happily reads it as the
 * equation "5 and". A candidate span is prose, not maths, when it cannot be
 * a well-formed inline equation:
 *
 * - its body ends in whitespace (`$5 and $10`), or
 * - its would-be closing `$` is itself followed by a digit, i.e. it opens
 *   another amount (`$15m in bonuses [!1](…) … **$1 salary**`, `$5-$10`), or
 * - its body crosses a paragraph break or a Markdown link destination
 *   (`](url)`), neither of which occurs inside an inline equation.
 *
 * The opening `$` is then escaped and left as literal text.
 */
function isCurrencySpan(source: string, start: number, end: number): boolean {
  const body = source.slice(start + 1, end);
  const after = source[end + 1];
  return (
    body.length > 0 &&
    (body.trimEnd() !== body ||
      (after !== undefined && after >= '0' && after <= '9') ||
      /\n[^\S\n]*\n/.test(body) ||
      body.includes(']('))
  );
}

export function normalizeMathDelimiters(source: string): string {
  if (!source.includes('\\(') && !source.includes('\\[') && !source.includes('$')) {
    return source;
  }

  let out = '';
  let i = 0;
  while (i < source.length) {
    const fence = fenceAt(source, i);
    if (fence) {
      const end = source.indexOf(fence, i + fence.length);
      const stop = end === -1 ? source.length : end + fence.length;
      out += source.slice(i, stop);
      i = stop;
      continue;
    }

    if (source[i] === '`') {
      const end = source.indexOf('`', i + 1);
      const stop = end === -1 ? i + 1 : end + 1;
      out += source.slice(i, stop);
      i = stop;
      continue;
    }

    if (source[i] === '\\' && source[i + 1] === '(') {
      const end = source.indexOf('\\)', i + 2);
      if (end !== -1) {
        out += '$' + source.slice(i + 2, end) + '$';
        i = end + 2;
        continue;
      }
    }

    if (source[i] === '\\' && source[i + 1] === '[') {
      const end = source.indexOf('\\]', i + 2);
      if (end !== -1) {
        // A display equation must sit on its own lines for remark-math to
        // treat it as a flow `math` node rather than inline text.
        out += '\n\n$$\n' + source.slice(i + 2, end) + '\n$$\n\n';
        i = end + 2;
        continue;
      }
    }

    if (source[i] === '$' && source[i - 1] !== '\\') {
      if (source[i + 1] === '$') {
        out += '$$';
        i += 2;
        continue;
      }
      const end = source.indexOf('$', i + 1);
      if (end !== -1) {
        const body = source.slice(i + 1, end);
        if (isCurrencySpan(source, i, end)) {
          out += '\\$';
          i += 1;
          continue;
        }
        if (body.length > 0) {
          // A complete, well-formed span: copy it whole so its closing `$`
          // is not reconsidered as the opening of another span.
          out += '$' + body + '$';
          i = end + 1;
          continue;
        }
      } else if (source[i + 1] !== undefined && source[i + 1] >= '0' && source[i + 1] <= '9') {
        // No closing `$` in the source, but one converted from `\(…\)` below
        // could pair with this amount once normalised, so escape it anyway.
        out += '\\$';
        i += 1;
        continue;
      }
    }

    out += source[i];
    i += 1;
  }
  return out;
}
