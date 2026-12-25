import { reactive } from "vue";
import { store } from "./store";

export type View = "lib" | "practice" | "about";
export type Song = Record<string, any> & { id: string; title: string };

// 跨畫面共用的狀態：對應 static/app.js 的 show()、S.song、ytOn、ST
export const app = reactive({
  view: "lib" as View,
  song: null as Song | null,          // 開啟的歌；練唱畫面移植後由 openSong 填完整資料
  ytOn: store.get("ytOn", false),     // 2.3.1：YouTube 下載預設隱藏
  hq: null as null | { state: string },
  hqModel: "",
  pitchAlgo: 0,   // 伺服器回報之前是 0：還不知道，先不標
  live: store.get("liveMode", false),  // 直播模式：歌曲清單和練唱畫面一起顯示
});
// 要不要標「更新旋律分析」：比目前的版本舊，或是用 urktv 分析的（版本從 100 起，見 pipeline.py 的 PITCH_ALGO_ONNX）、設定已經換回 CREPE
export const pitchOutdated = (algo = 0) => app.pitchAlgo > 0 && (algo < app.pitchAlgo || (algo >= 100 && app.pitchAlgo < 100));
// 練唱畫面看得到的時候（直播模式下除了「關於開發者」都看得到）
// fork（B25 審查）：批次刪除中的歌；openSong 不開、也不套用這些歌（刪到一半打開會留下播放狀態）
export const DELETING = new Set<string>();
export const practiceShown = () => (app.live ? app.view !== "about" : app.view === "practice");
export const libShown = () => (app.live ? app.view !== "about" : app.view === "lib");

export function applyYt(on: boolean) {
  app.ytOn = !!on;
  document.body.classList.toggle("yt-on", app.ytOn);
  store.set("ytOn", app.ytOn);   // 下次開啟時馬上套用，不用等伺服器回應
}
applyYt(app.ytOn);
