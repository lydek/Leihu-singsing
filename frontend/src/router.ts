import { createRouter, createWebHashHistory } from "vue-router";
import HomeView from "./views/HomeView.vue";

// hash 模式（/#/xxx）：重新整理時 Flask 不用把每個路徑導回 index.html
export const router = createRouter({
  history: createWebHashHistory(),
  routes: [{ path: "/", component: HomeView }],
});
