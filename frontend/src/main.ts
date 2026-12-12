// 直接沿用原版樣式，畫面才能跟 static/index.html 逐一對照
import "../../static/style.css";
import "./styles/upstream-240.css";   // 上游 2.4.0 新增的規則（static/style.css 舊前端也在用，不改）
import "./styles/upstream-241.css";   // 上游 2.4.1 新增、修改的規則
import { createApp } from "vue";
import { api } from "./lib/api";
import { applyFont, loadServerPrefs, store } from "./lib/store";

// 先套用上次的字體避免閃一下，再跟伺服器的設定同步
applyFont(store.get("font", "huninn"));
const cfg = fetch("/api/config").then(r => r.json()).then(c => { applyFont(c.font); return c; }).catch(() => null);

// 外部網站連結用系統的瀏覽器開啟（桌面程式視窗裡不能直接開別的網站）
document.addEventListener("click", e => {
  const a = (e.target as Element).closest<HTMLAnchorElement>("a[data-ext]");
  if (!a) return;
  e.preventDefault();
  api("/api/open-url", { json: { url: a.href } }).catch(() => window.open(a.href, "_blank"));
});

// 音量類設定要先寫進 localStorage：練唱畫面的狀態（S、MIC）在模組載入時就讀，所以 App 等模組在這之後才載入
loadServerPrefs().then(async () => {
  const [{ default: App }, { setOutputs }] = await Promise.all([import("./App.vue"), import("./practice/engine")]);
  cfg.then(c => { if (c) setOutputs(c.audio_out, c.monitor_out); });
  createApp(App).mount("#app");
});
