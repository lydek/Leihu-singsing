import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// 建置結果放進 Flask 已經在 serve 的 static/，網址是 http://127.0.0.1:8765/static/v2/
export default defineConfig({
  plugins: [vue()],
  base: "/static/v2/",
  build: {
    outDir: "../static/v2",
    emptyOutDir: true,
  },
  server: {
    // 開發時 API 轉給本機的練唱台伺服器（app.py，預設 8765）
    proxy: { "/api": "http://127.0.0.1:8765" },
  },
});
