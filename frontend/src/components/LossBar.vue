<template>
  <div class="lossbar">
    <!-- the headline: where does everything end up, by kind -->
    <div class="loss-stack" role="img" :aria-label="summaryLabel">
      <div v-for="s in summary.filter((x) => !x.overlay)" :key="s.id" class="loss-seg" :style="{ width: Math.max(s.fraction, 0) * 100 + '%', background: s.color }" :title="`${s.label}: ${pct(s.fraction)}`" />
    </div>
    <div class="loss-kpis">
      <div v-for="s in summary" :key="s.id" class="loss-kpi" :title="s.hint">
        <i :style="{ background: s.color }" />
        <span class="loss-kpi-val">{{ pct(s.fraction) }}</span>
        <span class="muted small">{{ s.label }}</span>
      </div>
    </div>

    <p v-if="passThrough && exitFraction > 0" class="muted small loss-note">
      The exit surface lets light go on, so the {{ pct(exitFraction) }} that passes through it also continues and ends up in the rows below (typically as “escaped”). It is shown separately and is not part of the bar.
    </p>

    <!-- the parts that take the light, biggest first -->
    <template v-if="absorbed.length">
      <div class="loss-head">
        <span class="loss-title">Absorbed by part</span>
        <span class="muted small">{{ absorbed.length }} part{{ absorbed.length === 1 ? "" : "s" }} · {{ pct(absorbedTotal) }} in total</span>
        <span class="loss-spacer" />
        <input v-if="absorbed.length > 12" v-model="query" class="loss-search" type="search" placeholder="Filter parts…" />
        <div class="seg loss-sort">
          <button :class="{ on: sort === 'loss' }" title="Biggest loss first" @click="sort = 'loss'">By loss</button>
          <button :class="{ on: sort === 'name' }" title="Alphabetical" @click="sort = 'name'">By name</button>
        </div>
      </div>

      <ul class="loss-rows">
        <li v-for="r in visibleRows" :key="r.key" class="loss-row" :class="{ other: r.other }">
          <div class="loss-row-top">
            <i :style="{ background: r.color }" />
            <span class="loss-name" :title="r.path || r.name">{{ r.name }}</span>
            <span class="loss-cum muted small" :title="'Cumulative share of the absorbed light, biggest part first'">{{ r.cum !== null ? pct(r.cum / (absorbedTotal || 1), 0) + ' cum.' : '' }}</span>
            <span class="loss-val">{{ pct(r.fraction) }}</span>
          </div>
          <div class="loss-track" :title="r.path || r.name">
            <div class="loss-fill" :style="{ width: relWidth(r.fraction), background: r.color }">
              <div v-if="r.volume > 0.0005 && r.fraction > 0" class="loss-vol" :style="{ width: (r.volume / r.fraction) * 100 + '%' }" title="Absorbed inside the material (volume)" />
            </div>
          </div>
          <div v-if="r.sub" class="loss-sub muted small">{{ r.sub }}</div>
        </li>
      </ul>

      <button v-if="hiddenCount > 0 || expanded" class="loss-more" @click="expanded = !expanded">
        {{ expanded ? "Show the biggest only" : `Show all ${absorbed.length} parts (${hiddenCount} more)` }}
      </button>
      <p class="muted small loss-legend">
        <span class="loss-vol-swatch" /> darker part of a bar = absorbed inside the material (volume), the rest = at its surface. Bars are scaled to the biggest part.
      </p>
    </template>

    <template v-if="escaped.length">
      <div class="loss-head"><span class="loss-title">Escaped</span></div>
      <ul class="loss-rows">
        <li v-for="(l, i) in escaped" :key="'e' + i" class="loss-row">
          <div class="loss-row-top"><i :style="{ background: KIND_COLOR.escaped }" /><span class="loss-name">{{ l.name }}</span><span class="loss-val">{{ pct(l.fraction) }}</span></div>
        </li>
      </ul>
    </template>

    <template v-if="problems.length">
      <div class="loss-head"><span class="loss-title">Tracing accuracy</span></div>
      <ul class="loss-rows">
        <li v-for="(l, i) in problems" :key="'p' + i" class="loss-row">
          <div class="loss-row-top"><i :style="{ background: KIND_COLOR.error }" /><span class="loss-name">{{ l.name }}</span><span class="loss-val">{{ pct(l.fraction) }}</span></div>
        </li>
      </ul>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import type { LossItem } from "../api";

/** `throughExit`: the share of the emitted flux that crosses pass-through exit surfaces (they have no row of their own in `items`). */
const props = defineProps<{ items: LossItem[]; passThrough?: boolean; throughExit?: number }>();

const KIND_COLOR = { exit: "#16a34a", absorbed: "#ea580c", escaped: "#94a3b8", error: "#e11d48" };
const TOP = 8;

const sort = ref<"loss" | "name">("loss");
const query = ref("");
const expanded = ref(false);

const pct = (f: number, nd = 1) => `${(f * 100).toFixed(nd)} %`;
const sumOf = (kinds: LossItem["kind"][]) => props.items.filter((l) => kinds.includes(l.kind)).reduce((a, l) => a + Math.max(l.fraction, 0), 0);

const exitFraction = computed(() => sumOf(["exit"]) || (props.passThrough ? props.throughExit ?? 0 : 0));
const exitOverlay = computed(() => sumOf(["exit"]) === 0 && !!props.passThrough);
const absorbedTotal = computed(() => sumOf(["absorbed"]));
const escaped = computed(() => props.items.filter((l) => l.kind === "escaped"));
const problems = computed(() => props.items.filter((l) => (l.kind === "error" || l.kind === "noise") && Math.abs(l.fraction) > 1e-6));

const summary = computed(() => {
  const out: { id: string; label: string; fraction: number; color: string; hint: string; overlay?: boolean }[] = [
    {
      id: "exit",
      label: exitOverlay.value ? "passes through the exit (carries on)" : "reaches the exit",
      fraction: exitFraction.value,
      color: KIND_COLOR.exit,
      hint: "Light that crosses the exit surface",
      overlay: exitOverlay.value,
    },
    { id: "absorbed", label: "absorbed", fraction: absorbedTotal.value, color: KIND_COLOR.absorbed, hint: "Light absorbed by a part (volume or surface)" },
    { id: "escaped", label: "escaped", fraction: sumOf(["escaped"]), color: KIND_COLOR.escaped, hint: "Light that left through any other surface into the open" },
  ];
  const err = sumOf(["error"]) + props.items.filter((l) => l.kind === "noise").reduce((a, l) => a + Math.abs(l.fraction), 0);
  if (err > 5e-4) out.push({ id: "error", label: "tracing errors", fraction: err, color: KIND_COLOR.error, hint: "Leaks, bounce limit, medium errors, roulette noise: should be near zero" });
  return out.filter((s) => s.fraction > 0 || s.id === "exit");
});
const summaryLabel = computed(() => summary.value.map((s) => `${s.label} ${pct(s.fraction)}`).join(", "));

// colour per part: a warm ramp from the biggest to the smallest loss
function rampColor(rank: number, n: number): string {
  const t = n <= 1 ? 0 : rank / (n - 1);
  return `hsl(${Math.round(18 + 30 * t)} ${Math.round(88 - 28 * t)}% ${Math.round(46 + 14 * t)}%)`;
}

interface Row { key: string; name: string; path?: string; fraction: number; volume: number; color: string; sub: string; cum: number | null; other?: boolean }

const absorbedSorted = computed(() => props.items.filter((l) => l.kind === "absorbed").slice().sort((a, b) => b.fraction - a.fraction));
const absorbed = absorbedSorted;

const rows = computed<Row[]>(() => {
  const n = absorbedSorted.value.length;
  let cum = 0;
  const all: Row[] = absorbedSorted.value.map((l, i) => {
    cum += l.fraction;
    const where = l.path && l.path !== l.name ? l.path.split("/").filter(Boolean).slice(0, -1).slice(-2).join(" / ") : "";
    const vol = l.volume ?? 0;
    const surf = l.surface ?? 0;
    const parts: string[] = [];
    if (where) parts.push(where);
    if (vol > 0.0005) parts.push(`volume ${pct(vol)} · surface ${pct(surf)}`);
    return { key: `${l.path ?? l.name}#${i}`, name: l.name, path: l.path, fraction: l.fraction, volume: vol, color: rampColor(i, n), sub: parts.join("  —  "), cum };
  });
  return all;
});

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase();
  let r = rows.value;
  if (q) r = r.filter((x) => x.name.toLowerCase().includes(q) || (x.path ?? "").toLowerCase().includes(q));
  if (sort.value === "name") r = r.slice().sort((a, b) => a.name.localeCompare(b.name));
  return r;
});

const collapsed = computed(() => !expanded.value && !query.value.trim() && sort.value === "loss" && filtered.value.length > TOP + 1);
const hiddenCount = computed(() => (filtered.value.length > TOP + 1 ? filtered.value.length - TOP : 0));

const visibleRows = computed<Row[]>(() => {
  if (!collapsed.value) return filtered.value;
  const head = filtered.value.slice(0, TOP);
  const rest = filtered.value.slice(TOP);
  const frac = rest.reduce((a, r) => a + r.fraction, 0);
  const vol = rest.reduce((a, r) => a + r.volume, 0);
  return [...head, { key: "other", name: `${rest.length} smaller parts`, fraction: frac, volume: vol, color: "#9ca3af", sub: "", cum: null, other: true }];
});

const maxFraction = computed(() => Math.max(1e-9, ...absorbedSorted.value.map((l) => l.fraction)));
const relWidth = (f: number) => `${Math.max(0.8, (Math.max(f, 0) / maxFraction.value) * 100)}%`;
</script>

<style scoped>
.lossbar { display: flex; flex-direction: column; gap: 8px; }
.loss-stack { display: flex; height: 22px; border-radius: var(--radius-sm); overflow: hidden; border: 1px solid var(--neutral-4); }
.loss-seg { height: 100%; min-width: 1px; }
.loss-kpis { display: flex; flex-wrap: wrap; gap: 6px 18px; }
.loss-kpi { display: inline-flex; align-items: baseline; gap: 6px; }
.loss-kpi i { width: 10px; height: 10px; border-radius: 3px; align-self: center; flex: none; }
.loss-kpi-val { font-weight: 700; font-size: 1.05rem; font-variant-numeric: tabular-nums; }
.loss-note { margin: 0; padding: 6px 8px; border-left: 3px solid var(--neutral-6); background: var(--neutral-2); border-radius: var(--radius-sm); }
.loss-head { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
.loss-title { font-weight: 700; font-size: 0.85rem; }
.loss-spacer { flex: 1; }
.loss-search { width: 150px; padding: 3px 8px; font: inherit; font-size: 0.8rem; }
.loss-sort button { padding: 2px 8px; font-size: 0.75rem; }
.loss-rows { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 7px; }
.loss-row { display: flex; flex-direction: column; gap: 2px; }
.loss-row.other .loss-name { font-style: italic; }
.loss-row-top { display: flex; align-items: center; gap: 8px; font-size: 0.82rem; }
.loss-row-top i { width: 11px; height: 11px; border-radius: 3px; flex: none; }
.loss-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.loss-cum { white-space: nowrap; }
.loss-val { font-weight: 600; font-variant-numeric: tabular-nums; min-width: 56px; text-align: right; }
.loss-track { height: 7px; border-radius: 4px; background: var(--neutral-3); overflow: hidden; }
.loss-fill { height: 100%; border-radius: 4px; position: relative; overflow: hidden; }
.loss-vol { position: absolute; left: 0; top: 0; bottom: 0; background: rgba(0, 0, 0, 0.35); }
.loss-sub { padding-left: 19px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.loss-more { align-self: flex-start; background: none; border: none; color: var(--accent-11, #2563eb); cursor: pointer; font: inherit; font-size: 0.8rem; padding: 2px 0; }
.loss-more:hover { text-decoration: underline; }
.loss-legend { margin: 0; display: flex; align-items: center; gap: 6px; }
.loss-vol-swatch { width: 14px; height: 7px; border-radius: 3px; background: linear-gradient(to right, rgba(0, 0, 0, 0.35) 50%, #ea580c 50%); display: inline-block; }
</style>
