import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// 建置結果放進 Flask 已經在 serve 的 static/，首頁 http://127.0.0.1:8765/ 就是它（舊前端在 /?classic=1）；
// 也可以直接開 /static/v2/index.html（Flask 的 static 不會自動給資料夾的 index，/static/v2/ 是 404）
const SERVER = "http://127.0.0.1:8765";
// app.py 的 _local_only 只接受自己的 Origin：開發伺服器自己頁面送出的請求改成伺服器的 Origin，其他網站的照樣被擋
const api = {
  target: SERVER,
  configure: (proxy: any) => proxy.on("proxyReq", (req: any, inReq: any) => {
    if (inReq.headers.origin === `http://${inReq.headers.host}`) req.setHeader("origin", SERVER);
  }),
};
export default defineConfig({
  // /static/... 的圖片沿用 Flask 提供的原檔，不打包進 v2
  plugins: [vue({ template: { transformAssetUrls: { includeAbsolute: false } } }), {
    // 開發時的說明頁：和建置（scripts/build-help.mts）一樣由 src/help/render.ts 產生
    name: "leihu-help",
    configureServer(server) {
      server.middlewares.use(async (req, res, next) => {
        if (req.url?.split(/[?#]/)[0] !== "/static/v2/help.html") return next();
        try {
          const { renderPage } = await server.ssrLoadModule("/src/help/render.ts");
          res.setHeader("Content-Type", "text/html; charset=utf-8");
          res.end(await renderPage());
        } catch (e) { next(e); }
      });
    },
  }],
  base: "/static/v2/",
  build: {
    outDir: "../static/v2",
    emptyOutDir: true,
  },
  server: {
    // 開發時 API 轉給本機的練唱台伺服器（app.py，預設 8765）
    // 原版的字型、圖片、說明頁也在 static/ 底下（v2 自己除外）
    proxy: {
      "/api": api,
      "^/static/(?!v2/)": SERVER,
    },
  },
});
