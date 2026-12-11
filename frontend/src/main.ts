// 直接沿用原版樣式，畫面才能跟 static/index.html 逐一對照
import "../../static/style.css";
import { createApp } from "vue";
import App from "./App.vue";
import { api } from "./lib/api";
import { applyFont, loadServerPrefs, store } from "./lib/store";
import { setOutputs } from "./practice/engine";

// 先套用上次的字體避免閃一下，再跟伺服器的設定同步
applyFont(store.get("font", "huninn"));
fetch("/api/config").then(r => r.json()).then(c => { applyFont(c.font); setOutputs(c.audio_out, c.monitor_out); }).catch(() => {});

// 外部網站連結用系統的瀏覽器開啟（桌面程式視窗裡不能直接開別的網站）
document.addEventListener("click", e => {
  const a = (e.target as Element).closest<HTMLAnchorElement>("a[data-ext]");
  if (!a) return;
  e.preventDefault();
  api("/api/open-url", { json: { url: a.href } }).catch(() => window.open(a.href, "_blank"));
});

loadServerPrefs().then(() => createApp(App).mount("#app"));
