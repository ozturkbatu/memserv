"use strict";
/* Small markdown renderer for the note viewer. Safe by construction: every piece of text is escaped before any tag is
   added, tags come only from fixed patterns, and links are limited to http, https and mailto. */
(function (root) {
  const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  const safeUrl = (u) => (/^(https?:|mailto:)/i.test(u) ? u : null);
  const anchor = (url, html) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${html}</a>`;

  function inline(raw) {
    const keep = [];
    const hold = (html) => { keep.push(html); return "\u0000" + (keep.length - 1) + "\u0000"; };
    let t = String(raw).replace(/\u0000/g, "");
    t = t.replace(/`([^`\n]+)`/g, (_, c) => hold("<code>" + esc(c) + "</code>"));
    t = t.replace(/!\[\[([^\]]+)\]\]/g, (_, x) => hold('<span class="embed">' + esc(x.split("|")[0]) + "</span>"));
    t = t.replace(/!\[([^\]]*)\]\([^)]*\)/g, (_, alt) => hold('<span class="embed">' + esc(alt || "image") + "</span>"));
    t = t.replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_, target, alias) => {
      const label = (alias || target.replace(/#.*$/, "").split("/").pop() || target).trim();
      return hold(`<a class="wl" data-t="${esc(target.trim())}">${esc(label)}</a>`);
    });
    t = t.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, (_, text, url) => {
      const u = safeUrl(url);
      return hold(u ? anchor(u, inline(text)) : esc(text));
    });
    t = t.replace(/(^|[\s(])(https?:\/\/[^\s<>)\]]+)/g, (_, pre, url) => pre + hold(anchor(url, esc(url))));
    t = esc(t);
    t = t.replace(/\*\*([^*]+?)\*\*/g, "<strong>$1</strong>").replace(/__([^_]+?)__/g, "<strong>$1</strong>");
    t = t.replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\*)/g, "$1<em>$2</em>").replace(/(^|[^\w])_([^_\s][^_]*?)_(?!\w)/g, "$1<em>$2</em>");
    t = t.replace(/~~(.+?)~~/g, "<del>$1</del>").replace(/==(.+?)==/g, "<mark>$1</mark>");
    return t.replace(/\u0000(\d+)\u0000/g, (_, i) => keep[+i] || "");
  }

  const isFence = (l) => /^\s*(`{3,}|~{3,})/.test(l);
  const isHeading = (l) => /^#{1,6}\s+\S/.test(l);
  const isHr = (l) => /^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(l);
  const isQuote = (l) => /^\s{0,3}>/.test(l);
  const isItem = (l) => /^(\s*)([-*+]|\d+[.)])\s+\S/.test(l);
  const isSep = (l) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(l) && l.includes("-");
  const cells = (l) => l.trim().replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, "|"));
  const startsBlock = (l, next) => isFence(l) || isHeading(l) || isHr(l) || isQuote(l) || isItem(l) || (l.includes("|") && next !== undefined && isSep(next));

  function renderList(items) {
    let html = ""; const stack = [];
    for (const it of items) {
      while (stack.length && it.indent < stack[stack.length - 1].indent) html += "</li></" + stack.pop().tag + ">";
      const top = stack[stack.length - 1];
      if (!top || it.indent > top.indent) { const tag = it.ordered ? "ol" : "ul"; stack.push({ indent: it.indent, tag }); html += `<${tag}><li>`; }
      else html += "</li><li>";
      const task = it.text.match(/^\[( |x|X)\]\s+(.*)$/);
      html += task ? `<span class="task">${task[1] === " " ? "☐" : "☑"}</span>${inline(task[2])}` : inline(it.text);
    }
    while (stack.length) html += "</li></" + stack.pop().tag + ">";
    return html;
  }

  function blocks(lines) {
    const out = []; let i = 0;
    while (i < lines.length) {
      const line = lines[i]; let m;
      if (/^\s*$/.test(line)) { i++; continue; }
      if ((m = line.match(/^\s*(`{3,}|~{3,})/))) {
        const fence = m[1], buf = []; i++;
        while (i < lines.length && !lines[i].trim().startsWith(fence)) buf.push(lines[i++]);
        i++; out.push('<pre class="code"><code>' + esc(buf.join("\n")) + "</code></pre>"); continue;
      }
      if (isHeading(line)) { m = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); i++; continue; }
      if (isHr(line)) { out.push("<hr>"); i++; continue; }
      if (isQuote(line)) {
        const buf = [];
        while (i < lines.length && isQuote(lines[i])) buf.push(lines[i++].replace(/^\s{0,3}>\s?/, ""));
        const c = buf[0].match(/^\[!(\w+)\][+-]?\s*(.*)$/);
        if (c) out.push(`<div class="callout c-${esc(c[1].toLowerCase())}"><div class="ct">${inline(c[2] || c[1])}</div>${blocks(buf.slice(1))}</div>`);
        else out.push("<blockquote>" + blocks(buf) + "</blockquote>");
        continue;
      }
      if (line.includes("|") && i + 1 < lines.length && isSep(lines[i + 1])) {
        const head = cells(line); i += 2; const rows = [];
        while (i < lines.length && lines[i].includes("|") && !/^\s*$/.test(lines[i])) rows.push(cells(lines[i++]));
        out.push('<div class="tw"><table><thead><tr>' + head.map((h) => `<th>${inline(h)}</th>`).join("") + "</tr></thead><tbody>" +
          rows.map((r) => "<tr>" + head.map((_, k) => `<td>${inline(r[k] || "")}</td>`).join("") + "</tr>").join("") + "</tbody></table></div>");
        continue;
      }
      if (isItem(line)) {
        const items = [];
        while (i < lines.length) {
          const l = lines[i], im = l.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
          if (im && !isHr(l)) { items.push({ indent: im[1].replace(/\t/g, "    ").length, ordered: /\d/.test(im[2]), text: im[3] }); i++; }
          else if (/^\s*$/.test(l) && i + 1 < lines.length && isItem(lines[i + 1])) i++;
          else if (items.length && /^\s{2,}\S/.test(l) && !isItem(l)) { items[items.length - 1].text += " " + l.trim(); i++; }
          else break;
        }
        out.push(renderList(items)); continue;
      }
      const buf = [line]; i++;
      while (i < lines.length && !/^\s*$/.test(lines[i]) && !startsBlock(lines[i], lines[i + 1])) buf.push(lines[i++]);
      out.push("<p>" + buf.map(inline).join("<br>") + "</p>");
    }
    return out.join("\n");
  }

  function frontmatter(y) {
    const rows = y.split("\n").filter((l) => /^[A-Za-z0-9_-]+\s*:/.test(l)).map((l) => {
      const k = l.indexOf(":");
      return `<span>${esc(l.slice(0, k).trim())}</span><b>${esc(l.slice(k + 1).trim())}</b>`;
    });
    return rows.length ? '<div class="fm">' + rows.join("") + "</div>" : "";
  }

  function render(src) {
    src = String(src).replace(/\r\n?/g, "\n");
    let fm = ""; const m = src.match(/^---\n([\s\S]*?)\n---[ \t]*(\n|$)/);
    if (m) { src = src.slice(m[0].length); fm = frontmatter(m[1]); }
    return fm + blocks(src.split("\n"));
  }

  root.mdRender = render;
  if (typeof module !== "undefined" && module.exports) module.exports = { render };
})(typeof window !== "undefined" ? window : globalThis);
