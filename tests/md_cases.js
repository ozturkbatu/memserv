// Run with: node tests/md_cases.js [folder-of-markdown-notes]
const { render } = require("../src/memserv/ui/md.js");
const fs = require("fs"), path = require("path");
let fails = 0;
const ok = (name, cond, extra) => { if (!cond) { fails++; console.log("FAIL", name, extra || ""); } };
const has = (name, src, frag) => { const h = render(src); ok(name, h.includes(frag), h); };
const hasnt = (name, src, frag) => { const h = render(src); ok(name, !h.includes(frag), h); };
// a browser ignores text inside quoted attribute values, so blank them before looking for event handlers
const dangerous = (h) => /<script|<img|<iframe|<svg|<object|<embed|<style|<link|<meta/i.test(h) ||
  /<[^>]*\son\w+\s*=/i.test(h.replace(/"[^"]*"/g, '""')) || /href="\s*(javascript|data|vbscript):/i.test(h);

// the detector itself must catch real problems, or the checks below prove nothing
ok("detector flags script", dangerous("<script>x</script>"));
ok("detector flags handler", dangerous('<a href="https://a" onclick="x">y</a>'));
ok("detector flags js href", dangerous('<a href="javascript:x">y</a>'));
ok("detector passes safe", !dangerous('<a class="wl" data-t="a&quot; onclick=&quot;x">y</a>'));

// formatting
has("heading", "# Title", "<h1>Title</h1>");
has("h3", "### Sub", "<h3>Sub</h3>");
has("bold", "a **b** c", "<strong>b</strong>");
has("italic", "a *b* c", "<em>b</em>");
has("italic underscore", "a _b_ c", "<em>b</em>");
hasnt("snake_case untouched", "see my_var_name here", "<em>");
has("strike", "~~x~~", "<del>x</del>");
has("inline code", "use `a<b>` now", "<code>a&lt;b&gt;</code>");
has("fenced code escaped", "```js\n<b>x</b>\n```", "&lt;b&gt;x&lt;/b&gt;");
has("hr", "a\n\n---\n\nb", "<hr>");
has("ul", "- a\n- b", "<ul><li>a</li><li>b</li></ul>");
has("ol", "1. a\n2. b", "<ol><li>a</li><li>b</li></ol>");
has("nested list", "- a\n  - b\n- c", "<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul>");
has("task", "- [x] done\n- [ ] todo", '<span class="task">☑</span>done');
has("table", "| a | b |\n|---|---|\n| 1 | 2 |", "<th>a</th><th>b</th>");
has("table cell", "| a | b |\n|---|---|\n| 1 | 2 |", "<td>1</td><td>2</td>");
has("quote", "> hi", "<blockquote><p>hi</p></blockquote>");
has("callout", "> [!note] Heads up\n> body", 'class="callout c-note"');
has("frontmatter", "---\nbusiness: shared\ntype: idea\n---\n# T", '<div class="fm"><span>business</span><b>shared</b>');
hasnt("frontmatter not in body", "---\nbusiness: shared\n---\n# T", "<hr>");
has("wikilink alias", "see [[Folder/My Note#H|the note]]", 'data-t="Folder/My Note#H">the note</a>');
has("wikilink plain", "see [[Folder/My Note]]", ">My Note</a>");
has("link ok", "[x](https://a.com/p?q=1&r=2)", 'href="https://a.com/p?q=1&amp;r=2" target="_blank" rel="noopener noreferrer"');
has("autolink", "go to https://a.com now", 'href="https://a.com"');
has("embed is text", "![[file.png]]", 'class="embed"');
has("paragraph breaks", "a\nb", "a<br>b");

// hostile input must never produce active markup
const hostile = [
  "<script>alert(1)</script>", "# <img src=x onerror=alert(1)>", "[x](javascript:alert(1))", "[x](JaVaScRiPt:alert(1))",
  "[x](data:text/html;base64,AAAA)", "![a](http://evil.example/x.png)", '[a](http://x" onmouseover="alert(1))',
  "[[a\" onclick=\"alert(1)]]", "- <svg onload=alert(1)>", "> <iframe src=x>", "| <b onmouseover=x>a | b |\n|---|---|\n| <script> | 1 |",
  "`<script>`", "```\n</code></pre><script>alert(1)</script>\n```", "**<script>**", "_<script>_", "~~<script>~~",
  "https://a.com/<script>alert(1)</script>", "[<script>alert(1)</script>](https://a.com)", "---\nk: <script>alert(1)</script>\n---\nx",
  "[[<img src=x onerror=alert(1)>]]", "\u0000 0 \u0000", "<a href=\"javascript:alert(1)\">x</a>", "[x](vbscript:y)", "[x]( javascript:alert(1))",
];
hostile.forEach((src, i) => { const h = render(src); ok("hostile " + i + " " + JSON.stringify(src), !dangerous(h), h); });

// the real vault: nothing may throw or yield active markup
if (process.argv[2]) {
  let n = 0;
  const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).forEach((e) => {
    const p = path.join(d, e.name);
    if (e.isDirectory()) { if (!e.name.startsWith(".")) walk(p); }
    else if (e.name.endsWith(".md")) { n++; try { const h = render(fs.readFileSync(p, "utf8")); ok("vault " + p, !dangerous(h), h.slice(0, 200)); } catch (err) { ok("vault throw " + p, false, String(err)); } }
  });
  walk(process.argv[2]); console.log("rendered", n, "vault notes");
}
console.log(fails ? fails + " FAILED" : "all markdown checks passed");
process.exit(fails ? 1 : 0);
