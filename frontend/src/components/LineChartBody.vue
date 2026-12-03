<template>
  <div ref="root" class="linechart">
    <div v-if="title" class="hm-title"><span>{{ title }}</span></div>
    <svg :viewBox="`0 0 ${W} ${H}`" class="lc-svg" :style="{ height: H + 'px' }">
      <g class="lc-grid">
        <line v-for="t in yTicks" :key="'y' + t" :x1="L" :x2="W - R" :y1="py(t)" :y2="py(t)" />
        <line v-for="t in xTicks" :key="'x' + t" :x1="px(t)" :x2="px(t)" :y1="T" :y2="H - B" />
      </g>
      <g class="lc-axis">
        <text v-for="t in yTicks" :key="'yl' + t" :x="L - 4" :y="py(t) + 3" text-anchor="end">{{ tick(t) }}</text>
        <text v-for="t in xTicks" :key="'xl' + t" :x="px(t)" :y="H - B + 12" text-anchor="middle">{{ tick(t) }}</text>
        <text :x="(L + W - R) / 2" :y="H - 3" text-anchor="middle">{{ xLabel }}</text>
      </g>
      <line v-for="(v, i) in vlines" :key="'vl' + i" :x1="px(v.x)" :x2="px(v.x)" :y1="T" :y2="H - B" :stroke="v.color" stroke-dasharray="3 3" stroke-width="1.2" vector-effect="non-scaling-stroke" />
      <polyline v-for="s in series" :key="s.label" :points="points(s)" :stroke="s.color" :stroke-dasharray="s.dash ?? (s.dashed ? '4 3' : '')" fill="none" stroke-width="1.6" vector-effect="non-scaling-stroke" />
    </svg>
    <div v-if="series.length > 1 || series[0]?.label" class="lc-legend">
      <span v-for="s in series" :key="s.label"><i :style="{ background: s.color }" /> {{ s.label }}</span>
      <span v-for="(v, i) in vlines.filter((x) => x.label)" :key="'vll' + i"><i class="lc-dash" :style="{ borderColor: v.color }" /> {{ v.label }}</span>
      <span class="muted">{{ yLabel }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, ref } from "vue";


export interface Series {
  label: string;
  color: string;
  x: number[];
  y: (number | null)[];
  dashed?: boolean;
  /** An SVG dash pattern (overrides `dashed`). */
  dash?: string;
}
const props = withDefaults(defineProps<{ series: Series[]; title?: string; xLabel?: string; yLabel?: string; yMin?: number | null; vlines?: { x: number; color: string; label?: string }[] }>(), { title: "", xLabel: "", yLabel: "", yMin: 0, vlines: () => [] });

// the chart is drawn at the pixel size of its box, so the text is never stretched (the box can be a narrow column or the full width)
const root = ref<HTMLElement | null>(null);
const W = ref(320);
let ro: ResizeObserver | null = null;
onMounted(() => {
  const measure = () => {
    const w = root.value?.clientWidth ?? 0;
    if (w > 80) W.value = Math.round(w);
  };
  measure();
  ro = new ResizeObserver(measure);
  if (root.value) ro.observe(root.value);
});
onBeforeUnmount(() => ro?.disconnect());
// in an enlarged view the chart is as tall as the window allows
const H = ref(inject<boolean>("inPopout", false) ? Math.max(360, Math.round(window.innerHeight * 0.66)) : 176);
const T = 8;
const B = 34;
/** A short label for an axis value (2.5M, 40k, 0.25): the numbers must fit in the margin. */
function tick(v: number): string {
  const a = Math.abs(v);
  if (a >= 1e6) return `${+(v / 1e6).toPrecision(3)}M`;
  if (a >= 1e4) return `${+(v / 1e3).toPrecision(3)}k`;
  return `${+v.toPrecision(4)}`;
}

// the margins follow the labels that have to fit in them (9 px text is about 5.2 px per character)
const L = computed(() => 10 + 5.2 * Math.max(1, ...yTicks.value.map((v) => tick(v).length)));
const R = computed(() => 6 + 2.6 * Math.max(1, ...xTicks.value.map((v) => tick(v).length)));

const xr = computed(() => {
  const all = props.series.flatMap((s) => s.x);
  return [Math.min(...all, 0), Math.max(...all, 1e-9)] as [number, number];
});
const yr = computed(() => {
  const all = props.series.flatMap((s) => s.y.filter((v): v is number => v !== null));
  const hi = Math.max(...all, 1e-12);
  const lo = props.yMin === null ? Math.min(...all, 0) : props.yMin;
  return [lo, hi * 1.08] as [number, number];
});
const px = (x: number) => L.value + ((x - xr.value[0]) / (xr.value[1] - xr.value[0] || 1)) * (W.value - L.value - R.value);
const py = (y: number) => H.value - B - ((y - yr.value[0]) / (yr.value[1] - yr.value[0] || 1)) * (H.value - B - T);
function ticks([lo, hi]: [number, number], n = 4) {
  const step = niceStep((hi - lo) / n);
  const first = Math.ceil(lo / step) * step;
  const out: number[] = [];
  for (let v = first; v <= hi + 1e-9; v += step) out.push(Math.round(v / step) * step);
  return out;
}
function niceStep(raw: number) {
  const e = Math.pow(10, Math.floor(Math.log10(raw || 1)));
  const f = raw / e;
  return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * e;
}
const xTicks = computed(() => ticks(xr.value));
const yTicks = computed(() => ticks(yr.value));
function points(s: Series) {
  return s.x
    .map((x, i) => (s.y[i] === null ? null : `${px(x).toFixed(1)},${py(s.y[i] as number).toFixed(1)}`))
    .filter(Boolean)
    .join(" ");
}
</script>
