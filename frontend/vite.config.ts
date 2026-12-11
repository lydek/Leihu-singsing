import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// 建置結果放進 Flask 已經在 serve 的 static/，網址是 http://127.0.0.1:8765/static/v2/
export default defineConfig({
  // /static/... 的圖片沿用 Flask 提供的原檔，不打包進 v2
  plugins: [vue({ template: { transformAssetUrls: { includeAbsolute: false } } })],
  base: "/static/v2/",
  build: {
    outDir: "../static/v2",
    emptyOutDir: true,
  },
  server: {
    // 開發時 API 轉給本機的練唱台伺服器（app.py，預設 8765）
    // 原版的字型、圖片、說明頁也在 static/ 底下（v2 自己除外）
    proxy: {
      "/api": "http://127.0.0.1:8765",
      "^/static/(?!v2/)": "http://127.0.0.1:8765",
    },
  },
});
