// 說明頁預先輸出：scripts/build-help.mjs（建置）和 vite.config.ts（開發伺服器）都用這裡產生整頁 HTML。
// 輸出的是不需要 JS 的靜態頁：安裝程式也把它複製成「使用說明.html」，直接從檔案開啟
import { createSSRApp } from "vue";
import { renderToString } from "vue/server-renderer";
import VERSION_RAW from "../../../VERSION?raw";
import CSS from "./help.css?raw";
import HelpPage from "./HelpPage.vue";

const SIDE = '<nav class="side" aria-label="本頁目錄"></nav>';

// 每個分頁左邊的目錄：列出那一頁有 id 的 h2、h3，不用在 HelpPage.vue 另外維護一份
export function sideNav(html: string): string {
  return html.split(/(?=<section class="panel")/).map(chunk => {
    if (!chunk.includes(SIDE)) return chunk;
    const links = [...chunk.matchAll(/<h([23])\b[^>]*\sid="([^"]+)"[^>]*>([\s\S]*?)<\/h\1>/g)]
      .map(([, lv, id, text]) => `<a href="#${id}"${lv === "3" ? ' class="sub"' : ""}>${text.replace(/<[^>]+>/g, "").trim()}</a>`);
    return chunk.replace(SIDE, SIDE.replace("></nav>", `>${links.join("")}</nav>`));
  }).join("");
}

export async function renderPage(): Promise<string> {
  const body = sideNav(await renderToString(createSSRApp(HelpPage)));
  // Windows 的 core.autocrlf 會讓原始檔是 CRLF：輸出一律 LF，各平台建出來的檔案才會一模一樣
  return `<!doctype html>
<html lang="zh-Hant-TW">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>雷虎練唱台 Fork ${VERSION_RAW.trim()} 使用說明</title>
<link rel="icon" href="/static/icon.ico">
<style>
${CSS}</style>
<style>.yt-only { display: none !important; } body.yt-on .yt-only { display: revert !important; }</style>
<script>fetch("/api/status").then(r => r.json()).then(s => { if (s.yt) document.body.classList.add("yt-on"); }).catch(() => {});</script>
</head>
<body>
${body}
<button type="button" id="to-top" aria-label="回到最上面" hidden>↑ 最上面</button>
<script>
{
  const b = document.getElementById("to-top");
  const focusTop = () => document.querySelector("#back:not([hidden]), .tabs a")?.focus({ preventScroll: true });
  addEventListener("scroll", () => {
    const hide = scrollY <= 400;
    if (hide && !b.hidden && document.activeElement === b) focusTop();
    b.hidden = hide;
  }, { passive: true });
  b.onclick = e => {
    scrollTo({ top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    if (e.detail) b.blur(); else focusTop();   // 按鈕等一下會消失：鍵盤按的，焦點先移到上面
  };
}
</script>
<script>
  // 直接用瀏覽器開啟這份說明時，隱藏「回到程式」的連結
  if (location.protocol === "file:") document.getElementById("back").hidden = true;
</script>
<script>
// 在雷虎練唱台程式裡看說明時，外部網站用系統的瀏覽器開啟，不要把程式視窗帶走
if (location.hostname === "127.0.0.1") document.addEventListener("click", e => {
  const a = e.target.closest('a[href^="http"]');
  if (!a) return;
  e.preventDefault();
  fetch("/api/open-url", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: a.href }) })
    .then(r => { if (!r.ok) window.open(a.href, "_blank"); });
});
</script>
<script>
// 連到收合的常見問題（#search 等）時展開那一題；再點同一個連結（網址沒變）也要展開
function openTarget(hash) {
  let id; try { id = decodeURIComponent(hash.slice(1)); } catch { return; }
  const d = id && document.getElementById(id); if (d instanceof HTMLDetailsElement) d.open = true;
}
addEventListener("hashchange", () => openTarget(location.hash));
document.addEventListener("click", e => { const a = e.target.closest('a[href^="#"]'); if (a) openTarget(a.getAttribute("href")); });
openTarget(location.hash);
</script>
</body>
</html>
`.replace(/\r\n/g, "\n");
}
