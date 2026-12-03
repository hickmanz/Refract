<template>
  <figure class="led-diagram">
    <svg :viewBox="`${-ext} ${-ext} ${2 * ext} ${2 * ext}`" :width="size" :height="size" role="img" :aria-label="caption">
      <!-- the emitting area of the library entry (fixed on the face) -->
      <rect v-if="outline.kind === 'rect'" :x="-outline.w / 2" :y="-outline.h / 2" :width="outline.w" :height="outline.h" class="outline" :stroke-width="lw" />
      <circle v-else-if="outline.kind === 'disc'" cx="0" cy="0" :r="outline.w / 2" class="outline" :stroke-width="lw" />
      <line :x1="-ext" y1="0" :x2="ext" y2="0" class="grid" :stroke-width="lw * 0.6" />
      <line x1="0" :y1="-ext" x2="0" :y2="ext" class="grid" :stroke-width="lw * 0.6" />

      <!-- footprint (90 % of the flux) and bright spot (the die) of each measured channel -->
      <polygon v-for="s in shapes" :key="'f' + s.id" :points="s.polygon" fill="none" :stroke="s.color" :stroke-width="lw" stroke-dasharray="0.08 0.06" opacity="0.7" />
      <g v-for="s in shapes" :key="'d' + s.id">
        <circle :cx="s.dot[0]" :cy="s.dot[1]" :r="dotR" :fill="s.color" stroke="#111" :stroke-width="lw * 0.6" />
        <text :x="s.dot[0]" :y="s.dot[1] - dotR * 1.6" class="lbl" :font-size="fs" text-anchor="middle">{{ s.id }}</text>
      </g>

      <!-- the LED's own axes: +X red, +Y green, from the LED's origin -->
      <g :transform="`translate(${origin[0]} ${origin[1]})`">
        <line x1="0" y1="0" :x2="ax[0]" :y2="ax[1]" stroke="#ef4444" :stroke-width="lw * 1.6" stroke-linecap="round" />
        <polygon :points="head(ax)" fill="#ef4444" />
        <text :x="ax[0] * 1.22" :y="ax[1] * 1.22" class="lbl x" :font-size="fs * 1.2" text-anchor="middle" dominant-baseline="middle">X</text>
        <line x1="0" y1="0" :x2="ay[0]" :y2="ay[1]" stroke="#22c55e" :stroke-width="lw * 1.6" stroke-linecap="round" />
        <polygon :points="head(ay)" fill="#22c55e" />
        <text :x="ay[0] * 1.22" :y="ay[1] * 1.22" class="lbl y" :font-size="fs * 1.2" text-anchor="middle" dominant-baseline="middle">Y</text>
      </g>
    </svg>
    <figcaption class="small muted">{{ caption }}</figcaption>
  </figure>
</template>

<script setup lang="ts">
import { computed } from "vue";
import type { LedModel } from "../../api";
import { channelSpots, dieOrder, ledFrame } from "../../utils/ledSource";

const props = withDefaults(
  defineProps<{
    model: LedModel | undefined;
    rotationDeg?: number;
    flip?: boolean;
    /** Nudge of the LED along its own axes, mm. */
    offset?: number[] | null;
    size?: number;
    /** Say how the face is seen ("emission toward you / into the part") in the caption. */
    placed?: boolean;
  }>(),
  { rotationDeg: 0, flip: false, offset: null, size: 150, placed: true },
);

const spots = computed(() => channelSpots(props.model));
const frame = computed(() => ledFrame({ rotation_deg: props.rotationDeg, flip: props.flip }));
// a point of the ray set (x, y in its own frame) on the face, then in the drawing (y up on screen = -y in the svg)
const nudge = computed<[number, number]>(() => [props.offset?.[0] ?? 0, props.offset?.[1] ?? 0]);
const origin = computed<[number, number]>(() => {
  const { ex, ey } = frame.value;
  return [nudge.value[0] * ex[0] + nudge.value[1] * ey[0], -(nudge.value[0] * ex[1] + nudge.value[1] * ey[1])];
});
function onFace(x: number, y: number): [number, number] {
  const { ex, ey } = frame.value;
  const [nx, ny] = nudge.value;
  const px = (x + nx) * ex[0] + (y + ny) * ey[0];
  const py = (x + nx) * ex[1] + (y + ny) * ey[1];
  return [px, -py];
}

const outline = computed(() => {
  const em = props.model?.emitter;
  if (em?.shape === "disc") return { kind: "disc" as const, w: em.size?.[0] ?? 1, h: em.size?.[0] ?? 1 };
  if (em?.shape === "point") return { kind: "none" as const, w: 0, h: 0 };
  return { kind: "rect" as const, w: em?.size?.[0] ?? 1.6, h: em?.size?.[1] ?? 1.6 };
});

const shapes = computed(() =>
  spots.value.map((s) => {
    const pts = s.footprint
      ? [
          [s.footprint.center[0] - s.footprint.half[0], s.footprint.center[1] - s.footprint.half[1]],
          [s.footprint.center[0] + s.footprint.half[0], s.footprint.center[1] - s.footprint.half[1]],
          [s.footprint.center[0] + s.footprint.half[0], s.footprint.center[1] + s.footprint.half[1]],
          [s.footprint.center[0] - s.footprint.half[0], s.footprint.center[1] + s.footprint.half[1]],
        ].map(([x, y]) => onFace(x, y))
      : [];
    const spot = s.spot ?? [0, 0];
    return { id: s.id, color: s.color, polygon: pts.map((p) => p.join(",")).join(" "), dot: onFace(spot[0], spot[1]) };
  }),
);

const ext = computed(() => {
  let m = Math.max(outline.value.w, outline.value.h) / 2;
  for (const s of shapes.value) {
    for (const p of [...s.polygon.split(" ").filter(Boolean).map((q) => q.split(",").map(Number)), s.dot]) m = Math.max(m, Math.abs(p[0]), Math.abs(p[1]));
  }
  m = Math.max(m, Math.abs(origin.value[0]) + 0.3, Math.abs(origin.value[1]) + 0.3);
  return Math.max(1.0, m * 1.18 + 0.15);
});
const lw = computed(() => ext.value * 0.012);
const fs = computed(() => ext.value * 0.1);
const dotR = computed(() => ext.value * 0.035);
const alen = computed(() => ext.value * 0.42);
const ax = computed<[number, number]>(() => [frame.value.ex[0] * alen.value, -frame.value.ex[1] * alen.value]);
const ay = computed<[number, number]>(() => [frame.value.ey[0] * alen.value, -frame.value.ey[1] * alen.value]);
function head(v: [number, number]): string {
  const len = Math.hypot(v[0], v[1]) || 1;
  const u = [v[0] / len, v[1] / len];
  const n = [-u[1], u[0]];
  const hl = ext.value * 0.09;
  const hw = ext.value * 0.045;
  const tip = [v[0] + u[0] * hl, v[1] + u[1] * hl];
  return `${tip.join(",")} ${v[0] + n[0] * hw},${v[1] + n[1] * hw} ${v[0] - n[0] * hw},${v[1] - n[1] * hw}`;
}

const caption = computed(() => {
  const order = dieOrder(spots.value);
  const side = props.placed ? (props.flip ? "Seen from outside the face; the LED shines into the part (flipped)" : "Seen from outside the face; the LED shines toward you") : "Seen from the emitting side";
  return `${side}.${order ? ` Dies along +X (red): ${order}.` : ""}`;
});
</script>

<style scoped>
.led-diagram { margin: 0; display: flex; flex-direction: column; align-items: flex-start; gap: 4px; }
svg { background: var(--neutral-2, #f4f4f5); border: 1px solid var(--neutral-6, #d4d4d8); border-radius: 6px; }
.outline { fill: none; stroke: var(--neutral-9, #71717a); }
.grid { stroke: var(--neutral-6, #d4d4d8); }
.lbl { fill: var(--neutral-11, #3f3f46); font-weight: 600; pointer-events: none; }
.lbl.x { fill: #ef4444; }
.lbl.y { fill: #22c55e; }
figcaption { max-width: 22em; line-height: 1.3; }
</style>
