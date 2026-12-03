<template>
  <section class="res-card angular-panel">
    <div class="hm-title"><span>{{ title }}</span></div>
    <div class="chip-row">
      <button v-for="t in tabs" :key="t.id" type="button" class="chip-btn" :class="{ on: tab === t.id }" @click="tab = t.id">{{ t.label }}</button>
    </div>

    <!-- which cuts through the beam -->
    <div v-if="hasPlanes && (tab === 'polar' || tab === 'intensity')" class="ang-bar">
      <span class="muted">Cut through the beam:</span>
      <span class="chip-row">
        <button v-if="tab === 'intensity'" type="button" class="chip-btn" :class="{ on: showAvg }" title="The intensity averaged all the way round the normal" @click="showAvg = !showAvg">average</button>
        <button v-for="p in PLANES" :key="p" type="button" class="chip-btn" :class="{ on: view.planes.includes(p) }" :title="planeHint(p)" @click="togglePlane(p)">{{ planeName(p) }}</button>
      </span>
      <label v-if="tab === 'intensity'" class="ang-check"><input v-model="relative" type="checkbox" /> relative to each curve's peak</label>
    </div>
    <p v-if="!hasPlanes && tab !== 'cumulative'" class="muted small">This run was simulated before directions were recorded around the normal. Run it again to cut the beam by plane; the average around the normal is shown.</p>

    <!-- intensity by angle -->
    <LineChart v-if="tab === 'intensity'" :series="intensitySeries" x-label="angle from the surface normal (degrees)" :y-label="relative ? 'relative' : 'cd'" :y-min="0" />

    <!-- flux inside a cone -->
    <template v-if="tab === 'cumulative'">
      <LineChart :series="cumulativeSeries" :vlines="coneLines" x-label="half angle of the cone around the normal (degrees)" y-label="lm inside the cone" />
      <p class="muted small">How much of the exit light is inside a cone of that half angle. Dashed lines: the widest angle at which each other surface is seen from the exit.</p>
    </template>

    <!-- polar plot -->
    <template v-if="tab === 'polar' && polarItems.length">
      <PopOut block title="Polar plot"><svg class="ang-polar" viewBox="0 0 300 172">
        <g :transform="`translate(${C} ${CY})`">
          <path v-for="f in [0.25, 0.5, 0.75, 1]" :key="f" class="ring" :d="`M${-R * f},0A${R * f},${R * f} 0 0 1 ${R * f},0`" />
          <line class="spoke" :x1="-R" y1="0" :x2="R" y2="0" />
          <line v-for="a in SPOKES" :key="a" class="spoke" x1="0" y1="0" :x2="R * Math.sin(a * D2R)" :y2="-R * Math.cos(a * D2R)" />
          <text v-for="a in SPOKES" :key="'t' + a" :x="(R + 9) * Math.sin(a * D2R)" :y="-(R + 9) * Math.cos(a * D2R) + (Math.abs(a) === 90 ? 3 : 0)" text-anchor="middle">{{ a }}°</text>
          <text v-for="f in [0.25, 0.5, 0.75, 1]" :key="'v' + f" :x="R * f" y="10" text-anchor="middle">{{ fmtNum(polarMax * f) }}</text>
          <text x="0" y="21" text-anchor="middle">cd</text>
          <path v-for="s in polarPaths" :key="s.key" :d="s.d" fill="none" :stroke="s.color" stroke-width="1.5" :stroke-dasharray="s.dash" />
          <path v-for="(s, i) in polarSpans" :key="'sp' + i" :d="s.d" fill="none" :stroke="s.color" stroke-width="3" opacity="0.7" stroke-linecap="butt" />
        </g>
      </svg></PopOut>
      <div class="lc-legend">
        <span v-for="l in polarLegend" :key="l.key"><i :style="{ background: l.color }" /> {{ l.label }}</span>
        <span v-if="polarSpans.length" class="muted">bars on the rim: where another surface sits in the cut, one ring per run</span>
      </div>
      <p class="muted small">Radius = intensity (cd), angle = angle from the normal; the left half of a cut is the opposite side of the exit.</p>
    </template>
    <p v-else-if="tab === 'polar'" class="muted small">The polar plot needs a run made with the new direction tally: run it again.</p>

    <!-- numbers -->
    <PopOut block v-if="aimedRows.length"><table class="data-table ang-table">
      <thead><tr><th>Run</th><th>Light aimed at</th><th>lm</th><th>of exit</th><th>Seen out to</th></tr></thead>
      <tbody>
        <tr v-for="r in aimedRows" :key="r.key"><td><i class="ang-dot" :style="{ background: r.color }" /> {{ r.label }}</td><td>{{ r.target }}</td><td>{{ fmtNum(r.lm) }}</td><td>{{ fmtPct(r.share, 0) }}</td><td>{{ r.maxPolar.toFixed(1) }}°</td></tr>
      </tbody>
    </table></PopOut>
    <p v-if="aimedRows.length" class="muted small">Light aimed at: the part of the exit light that leaves in the directions another surface covers, seen from the middle of the exit (it ignores anything in between and later bounces).</p>
    <p v-if="beamLines.length" class="muted small"><template v-for="b in beamLines" :key="b.key"><b :style="{ color: b.color }">{{ b.label }}</b>: the average direction of the light is {{ b.polar.toFixed(1) }}° from the normal<template v-if="b.polar > 1"> toward {{ b.az.toFixed(0) }}°</template>. </template></p>

    <!-- the 3D view -->
    <div v-if="show3d && hasPlanes" class="ang-opts">
      <span class="muted">In the 3D view:</span>
      <label title="Draw the cuts you picked as fans on the model"><input v-model="view.show3dPlanes" type="checkbox" /> cut planes</label>
      <label title="Draw cones round the surface normal"><input v-model="view.showCones" type="checkbox" /> angle cones</label>
      <label title="Draw an arrow along the average direction of the light"><input v-model="view.showBeam" type="checkbox" /> beam direction</label>
      <label title="Draw the light that falls on flat planes in front of the exit"><input v-model="view.showPlaneMaps" type="checkbox" /> light on planes</label>
    </div>
    <div v-if="show3d && hasPlanes && (view.showCones || view.showPlaneMaps)" class="ang-opts">
      <label v-if="view.showCones">cone angles (°) <input type="text" :value="view.coneAngles.join(', ')" @change="setCones(($event.target as HTMLInputElement).value)" /></label>
      <label v-if="view.showPlaneMaps">plane distances (mm) <input type="text" :value="view.planeDistances.join(', ')" @change="setDistances(($event.target as HTMLInputElement).value)" /></label>
    </div>

    <!-- light on planes (the same maps as in the 3D view) -->
    <template v-if="tab === 'planes'">
      <div v-if="single && planeMaps.length" class="ang-maps">
        <div v-for="m in planeMaps" :key="m.d">
          <HeatMap :title="`${fmtNum(m.d)} mm in front`" :values="m.values" :vmax="m.vmax" unit="lux" :u-mm="m.size" :v-mm="m.size" :axes="false" />
        </div>
      </div>
      <p v-else-if="!single" class="muted small">The plane maps show one run: open a single run to see them.</p>
      <p v-else class="muted small">The plane maps need a run made with the new direction tally: run it again.</p>
      <div class="ang-opts">
        <label>distances (mm) <input type="text" :value="view.planeDistances.join(', ')" @change="setDistances(($event.target as HTMLInputElement).value)" /></label>
      </div>
      <p class="muted small">An estimate of the light on a flat plane square to the exit's normal, from the exit's far-field intensity: lux = cd × cos³(angle) ÷ distance². It treats the exit as a point, so it is best from about three times the exit's size and out; each map has its own scale. For an exact answer put a receiver there and run the simulation again.</p>
    </template>
  </section>
</template>

<script setup lang="ts">
import PopOut from "./PopOut.vue";
import { computed, ref } from "vue";
import HeatMap from "./HeatMap.vue";
import LineChart, { type Series } from "./LineChart.vue";
import { fmtNum, fmtPct } from "../utils/colormap";
import { cumulativeFlux, fluxAimedAt, intensityAverage, intensityPlane, planeLux, planeSizeMm, targetSpanAlongPlane, type AngularData } from "../utils/angular";
import { useAngularView } from "../composables/useAngularView";

export interface AngularItem {
  key: string;
  label: string;
  color: string;
  angular: AngularData;
}
const props = withDefaults(defineProps<{ items: AngularItem[]; title?: string; show3d?: boolean }>(), { title: "Light by direction", show3d: false });

const view = useAngularView();
const PLANES = [0, 45, 90, 135];
const PLANE_COLORS = ["#2563eb", "#ea580c", "#16a34a", "#9333ea"];
const PLANE_DASH = ["", "6 3", "2 3", "8 3 2 3"];
const SPOKES = [-90, -60, -30, 0, 30, 60, 90];
const D2R = Math.PI / 180;
const C = 150;
const CY = 150;
const R = 124;

const tab = ref<"intensity" | "cumulative" | "polar" | "planes">("intensity");
const tabs = computed(() => [
  { id: "intensity" as const, label: "Intensity" },
  { id: "cumulative" as const, label: "Flux in a cone" },
  { id: "polar" as const, label: "Polar plot" },
  ...(props.show3d ? [{ id: "planes" as const, label: "Light on planes" }] : []),
]);
const showAvg = ref(true);
const relative = ref(false);
const single = computed(() => props.items.length === 1);
const polarItems = computed(() => props.items.filter((i) => i.angular.polar));
const hasPlanes = computed(() => polarItems.value.length > 0);

const planeName = (p: number) => (p === 0 ? "0° (along u)" : p === 90 ? "90° (along v)" : `${p}°`);
const planeHint = (p: number) => `A cut through the beam ${p}° round from the exit's u direction (the red arrow on the exit map)`;
function togglePlane(p: number) {
  const i = view.planes.indexOf(p);
  if (i >= 0) view.planes.splice(i, 1);
  else view.planes.push(p);
  view.planes.sort((a, b) => a - b);
}
function parseList(text: string, lo: number, hi: number): number[] {
  return text
    .split(/[\s,;]+/)
    .map(Number)
    .filter((v) => Number.isFinite(v) && v >= lo && v <= hi);
}
function setCones(text: string) {
  const v = parseList(text, 1, 89);
  if (v.length) view.coneAngles = v.slice(0, 8);
}
function setDistances(text: string) {
  const v = parseList(text, 10, 1e6);
  if (v.length) view.planeDistances = v.slice(0, 6);
}

/** Colour and dash of the curve of a run (colour) and a cut (dash); a single run is coloured by the cut instead. */
function style(item: AngularItem, plane: number | null) {
  if (plane === null) return { color: item.color, dash: "" };
  const pi = PLANES.indexOf(plane);
  if (props.items.length === 1) return { color: PLANE_COLORS[pi >= 0 ? pi : 0], dash: "" };
  return { color: item.color, dash: PLANE_DASH[pi >= 0 ? pi : 0] };
}

const intensitySeries = computed<Series[]>(() => {
  const out: Series[] = [];
  const many = props.items.length > 1;
  for (const it of props.items) {
    const cuts = it.angular.polar ? view.planes : [];
    const avg = intensityAverage(it.angular);
    const norm = (ys: number[]) => {
      if (!relative.value) return ys;
      const m = Math.max(...ys, 1e-12);
      return ys.map((v) => v / m);
    };
    if (showAvg.value || !cuts.length) {
      const st = style(it, null);
      out.push({ label: many ? `${it.label}${cuts.length || !hasPlanes.value ? " (average)" : ""}` : "average round the normal", color: st.color, x: avg.x, y: norm(avg.y), dash: st.dash });
    }
    for (const p of cuts) {
      const c = intensityPlane(it.angular, p);
      if (!c) continue;
      const st = style(it, p);
      out.push({ label: many ? `${it.label} · ${p}°` : `cut at ${p}°`, color: st.color, x: c.x, y: norm(c.y), dash: st.dash });
    }
  }
  return out;
});

const cumulativeSeries = computed<Series[]>(() => props.items.map((it) => ({ label: it.label, color: it.color, ...cumulativeFlux(it.angular) })));
const coneLines = computed(() =>
  props.items.flatMap((it) => (it.angular.targets ?? []).map((t) => ({ x: t.maxPolarDeg, color: it.color, label: props.items.length > 1 ? `${it.label}: ${t.name}` : t.name }))),
);

// -- polar plot ----------------------------------------------------------------------------------------------------------------------
const polarMax = computed(() => {
  let m = 1e-9;
  for (const it of polarItems.value) for (const p of view.planes) for (const v of intensityPlane(it.angular, p)?.y ?? []) m = Math.max(m, v);
  return m;
});
const polarPaths = computed(() => {
  const out: { key: string; d: string; color: string; dash: string }[] = [];
  for (const it of polarItems.value) {
    for (const p of view.planes) {
      const c = intensityPlane(it.angular, p);
      if (!c) continue;
      const pts = c.x.map((th, i) => {
        const r = (c.y[i] / polarMax.value) * R;
        return `${(r * Math.sin(th * D2R)).toFixed(2)},${(-r * Math.cos(th * D2R)).toFixed(2)}`;
      });
      const st = style(it, p);
      out.push({ key: `${it.key}-${p}`, d: "M" + pts.join("L"), color: st.color, dash: st.dash });
    }
  }
  return out;
});
const polarLegend = computed(() => {
  const out: { key: string; label: string; color: string }[] = [];
  for (const it of polarItems.value) {
    if (props.items.length > 1 && !out.some((o) => o.key === it.key)) out.push({ key: it.key, label: it.label, color: it.color });
  }
  if (props.items.length === 1) for (const p of view.planes) out.push({ key: "p" + p, label: planeName(p), color: style(props.items[0], p).color });
  return out;
});
/** Bars on the rim where another surface lies in a cut: one ring per run (the other surfaces can sit differently in each run's model). */
const polarSpans = computed(() => {
  const out: { d: string; color: string }[] = [];
  polarItems.value.forEach((it, idx) => {
    const rr = R + 3 + idx * 4;
    const arc = (a: number, b: number) => {
      const p = (t: number) => `${(rr * Math.sin(t * D2R)).toFixed(2)},${(-rr * Math.cos(t * D2R)).toFixed(2)}`;
      return `M${p(a)}A${rr},${rr} 0 0 ${b > a ? 1 : 0} ${p(b)}`;
    };
    for (const t of it.angular.targets ?? []) {
      for (const p of view.planes) {
        const s1 = targetSpanAlongPlane(t, p);
        if (s1) out.push({ d: arc(s1[0], s1[1]), color: it.color });
        const s2 = targetSpanAlongPlane(t, p + 180);
        if (s2) out.push({ d: arc(-s2[0], -s2[1]), color: it.color });
      }
    }
  });
  return out;
});
// -- numbers -------------------------------------------------------------------------------------------------------------------------
const aimedRows = computed(() => {
  const rows: { key: string; label: string; color: string; target: string; lm: number; share: number; maxPolar: number }[] = [];
  for (const it of polarItems.value) {
    const total = cumulativeFlux(it.angular).y.at(-1) ?? 0;
    for (const t of it.angular.targets ?? []) {
      const lm = fluxAimedAt(it.angular, t);
      rows.push({ key: `${it.key}-${t.id}`, label: it.label, color: it.color, target: t.name, lm, share: total > 0 ? lm / total : 0, maxPolar: t.maxPolarDeg });
    }
  }
  return rows;
});
const beamLines = computed(() =>
  polarItems.value.filter((it) => it.angular.meanBeam).map((it) => ({ key: it.key, label: it.label, color: it.color, polar: it.angular.meanBeam!.polarDeg, az: it.angular.meanBeam!.azimuthDeg })),
);

// -- light on planes -----------------------------------------------------------------------------------------------------------------
const planeMaps = computed(() => {
  const it = props.items[0];
  if (!single.value || !it?.angular.polar) return [];
  return view.planeDistances
    .map((d) => {
      const size = planeSizeMm(d);
      const values = planeLux(it.angular, d, size, 48);
      if (!values) return null;
      const vmax = Math.max(...values.flat(), 1e-9);
      return { d, size, values, vmax };
    })
    .filter((m): m is NonNullable<typeof m> => !!m);
});
</script>
