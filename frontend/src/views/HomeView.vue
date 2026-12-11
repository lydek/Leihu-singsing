<script setup lang="ts">
import { onMounted, ref } from "vue";

const version = ref("");
const error = ref("");

onMounted(async () => {
  try {
    const r = await fetch("/api/status");
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    version.value = String(data.version ?? "");
  } catch (e) {
    error.value = `連不到練唱台伺服器：${e instanceof Error ? e.message : e}`;
  }
});
</script>

<template>
  <main>
    <h1>雷虎練唱台</h1>
    <p v-if="error">{{ error }}</p>
    <p v-else-if="version">伺服器版本 {{ version }}</p>
  </main>
</template>
