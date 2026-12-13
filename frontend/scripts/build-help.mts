// 說明頁：用 Vite 的 SSR 載入 src/help/render.ts，輸出成純 HTML 到 static/help.html（commit 進 repo，舊前端和沒建置前端時都能用）。
// 接在 vite build 後面跑（vite build 會清空 static/v2）
import { writeFileSync } from "node:fs";
import { createServer } from "vite";

const server = await createServer({ server: { middlewareMode: true, hmr: false }, appType: "custom", logLevel: "warn" });
try {
  const { renderPage } = await server.ssrLoadModule("/src/help/render.ts");
  const out = new URL("../../static/help.html", import.meta.url);
  writeFileSync(out, await renderPage());
  console.log("說明頁：" + out.pathname);
} finally {
  await server.close();
}
