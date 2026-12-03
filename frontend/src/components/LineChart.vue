<template>
  <PopOut :title="title" block>
    <LineChartBody v-bind="props" />
  </PopOut>
</template>

<script setup lang="ts">
import PopOut from "./PopOut.vue";
import LineChartBody, { type Series } from "./LineChartBody.vue";

export type { Series };
// A line chart with a button that opens it in a large window; the drawing itself is LineChartBody.
const props = withDefaults(defineProps<{ series: Series[]; title?: string; xLabel?: string; yLabel?: string; yMin?: number | null; vlines?: { x: number; color: string; label?: string }[] }>(), { title: "", xLabel: "", yLabel: "", yMin: 0, vlines: () => [] });
</script>
