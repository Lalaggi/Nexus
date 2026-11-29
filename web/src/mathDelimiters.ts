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
 * equation "5 and". A dollar span whose body ends in whitespace is never
 * valid maths, so escape that opening `$` and let the rest stay literal.
 */
function isCurrencySpan(body: string): boolean {
  return body.length > 0 && body.trimEnd() !== body;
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
        if (isCurrencySpan(body)) {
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
      }
    }

    out += source[i];
    i += 1;
  }
  return out;
}
