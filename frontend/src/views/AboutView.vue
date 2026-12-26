<script setup lang="ts">
import { toggleMixExport } from "../practice/engine";

/* 隱藏功能：點 LINE Pay 圖片 10 下開啟／關閉「匯出調整後的音訊」（兩下之間超過 2 秒就重新計算）
   上游 1.4.8 刻意做成隱藏功能（release notes 寫「隱藏功能」，沒寫原因）；fork 跟著不公開、說明頁也不寫，要公開先跟上游確認 */
let n = 0, last = 0;
function payClick() {
  const now = Date.now();
  n = now - last > 2000 ? 1 : n + 1;
  last = now;
  if (n >= 10) { n = 0; toggleMixExport(); }
}
</script>

<template>
  <section id="view-about" class="about">
    <div class="about-card">
      <img src="/static/kenzi.png" alt="雷虎 KENZI 的頭像" class="about-avatar" width="160" height="160">
      <div>
        <h2>雷虎</h2>
        <p>一隻喜歡唱歌的毛毛雷虎，每天 19:00 在 Twitch 進行以歌回為主的直播。</p>
        <p><a href="https://www.twitch.tv/leihustore" data-ext class="about-link">https://www.twitch.tv/leihustore</a></p>
      </div>
    </div>
    <div class="about-card about-support">
      <p>如果這個練歌工具有確實幫到您，可以透過 LINEPAY 請雷虎喝杯飲料或延續開發。</p>
      <img src="/static/linepay.png" alt="LINE Pay 斗內 QR Code" class="about-pay" width="600" height="300" @click="payClick">
    </div>
  </section>
</template>
