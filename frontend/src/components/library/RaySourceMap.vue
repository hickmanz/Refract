<template>
  <canvas ref="canvas" class="ray-map" :width="px" :height="px" :style="{ width: size + 'px', height: size + 'px' }" :title="title" />
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import type { RaySource } from "../../api";

const props = withDefaults(defineProps<{ source: RaySource; color?: string; size?: number }>(), { color: "#f59e0b", size: 96 });
const canvas = ref<HTMLCanvasElement | null>(null);
const px = computed(() => props.source.map?.n ?? 24);
const title = computed(() => `Where the rays of this channel start, ±${props.source.map?.extent ?? 2} mm (brighter = more flux). The cross is the LED's centre after the shift.`);

function draw() {
  const c = canvas.value;
  const m = props.source.map;
  if (!c || !m) return;
  const g = c.getContext("2d");
  if (!g) return;
  const n = m.n;
  const img = g.createImageData(n, n);
  const col = [parseInt(props.color.slice(1, 3), 16), parseInt(props.color.slice(3, 5), 16), parseInt(props.color.slice(5, 7), 16)];
  for (let j = 0; j < n; j++) {
    for (let i = 0; i < n; i++) {
      const v = Math.sqrt(Math.max(0, m.values[j * n + i])); // rows run from -y up, so the image row is flipped
      const o = ((n - 1 - j) * n + i) * 4;
      img.data[o] = 24 + (col[0] - 24) * v;
      img.data[o + 1] = 24 + (col[1] - 24) * v;
      img.data[o + 2] = 28 + (col[2] - 28) * v;
      img.data[o + 3] = 255;
    }
  }
  g.putImageData(img, 0, 0);
  // the LED's centre after the shift (the set's own origin is at 0, so the shift moves the cross)
  const sh = props.source.shift ?? [0, 0];
  const cx = ((sh[0] + m.extent) / (2 * m.extent)) * n;
  const cy = n - ((sh[1] + m.extent) / (2 * m.extent)) * n;
  g.strokeStyle = "#ffffff";
  g.lineWidth = 0.6;
  g.beginPath();
  g.moveTo(cx - 2.5, cy);
  g.lineTo(cx + 2.5, cy);
  g.moveTo(cx, cy - 2.5);
  g.lineTo(cx, cy + 2.5);
  g.stroke();
}
onMounted(draw);
watch(() => [props.source.map, props.source.shift, props.color], draw, { deep: true });
</script>

<style scoped>
.ray-map { image-rendering: pixelated; border: 1px solid var(--neutral-6, #d4d4d8); border-radius: 4px; background: #181818; }
</style>
