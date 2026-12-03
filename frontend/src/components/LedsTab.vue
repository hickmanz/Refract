<template>
  <div class="tab-body">
    <p class="muted small">
      LEDs emit from a face of an LED part in your CAD (pick the emitting face), using a library model with its spectrum and angular pattern from the
      datasheet. Use <strong>Pick faces</strong> and click each LED once.
    </p>
    <CheckWarnings rematch-only />

    <div class="tab-actions">
      <PickButton :active="addActive" label="Pick faces to add LEDs" active-label="Picking LED faces: click to finish" @click="toggleAdd" />
      <label class="mini inline">
        <span>Model</span>
        <select v-model="ws.newLedModel.value">
          <option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }}</option>
        </select>
      </label>
    </div>

    <ul class="led-list">
      <li
        v-for="led in leds"
        :key="led.id"
        class="led-item"
        :class="{ off: led.enabled === false }"
        @mouseenter="ws.ledHighlight.value = led.id"
        @mouseleave="ws.ledHighlight.value = null"
        @focusin="ws.ledHighlight.value = led.id"
        @focusout="ws.ledHighlight.value = null"
      >
        <div class="led-head">
          <input :checked="led.enabled !== false" type="checkbox" title="Include this LED" @change="set(led, 'enabled', ($event.target as HTMLInputElement).checked)" />
          <input class="text-input name" :value="led.name" @change="set(led, 'name', ($event.target as HTMLInputElement).value)" />
          <button class="icon-btn" title="Duplicate" @click="duplicate(led)"><Copy :size="14" /></button>
          <button class="icon-btn" title="Remove" @click="remove(led)"><Trash2 :size="14" /></button>
        </div>
        <div class="led-fields">
          <label class="mini">
            <span>Model</span>
            <select :value="led.model" @change="set(led, 'model', ($event.target as HTMLSelectElement).value)">
              <option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }}</option>
            </select>
          </label>
          <label class="mini narrow">
            <span>Scale</span>
            <input :value="led.scale ?? 1" type="number" min="0" max="10" step="0.05" @change="set(led, 'scale', Number(($event.target as HTMLInputElement).value))" />
          </label>
        </div>
        <div class="led-place">
          <span class="small" :class="placed(led) ? '' : 'error'">
            <template v-if="placed(led)"><Check :size="13" /> {{ placementText(led) }}</template>
            <template v-else>Not placed on a face yet</template>
          </span>
          <label class="check small"><input :checked="!!led.placement.flip" type="checkbox" @change="setFlip(led, ($event.target as HTMLInputElement).checked)" /> flip</label>
          <PickButton :active="isRepick(led)" label="Re-pick face" active-label="Click a face…" @click="repick(led)" />
        </div>
        <div v-if="rayModel(led)" class="led-orient">
          <LedOrientationDiagram :model="modelOf(led)" :rotation-deg="led.placement.rotation_deg ?? 0" :flip="!!led.placement.flip" :offset="led.placement.offset_mm" :size="132" />
          <div class="orient-controls">
            <div class="orient-row">
              <span class="small orient-label">Rotation</span>
              <div class="orient-seg">
                <button v-for="d in [0, 90, 180, 270]" :key="d" class="btn small" :class="{ on: rot(led) === d }" @click="setRot(led, d)">{{ d }}°</button>
              </div>
            </div>
            <div class="orient-row">
              <span class="small orient-label">Turn by</span>
              <button class="icon-btn" title="Turn 90° clockwise (seen from outside the face)" @click="setRot(led, rot(led) - 90)"><RotateCw :size="14" /></button>
              <button class="icon-btn" title="Turn 90° counter-clockwise (seen from outside the face)" @click="setRot(led, rot(led) + 90)"><RotateCcw :size="14" /></button>
              <input class="deg" type="number" step="1" :value="rot(led)" title="Rotation in degrees, counter-clockwise seen from outside the face" @change="setRot(led, Number(($event.target as HTMLInputElement).value))" />
              <span class="small muted">°</span>
            </div>
            <div class="orient-row">
              <span class="small orient-label">X points</span>
              <PickButton :active="isOrientPick(led)" label="Pick a side face" active-label="Click a side face…" @click="pickOrient(led)" />
              <button v-if="led.placement.orient_ref" class="icon-btn" title="Back to the automatic direction" @click="clearOrient(led)"><X :size="14" /></button>
            </div>
            <p class="small muted orient-note">
              <template v-if="led.placement.orient_ref">The red X axis points out of {{ led.placement.orient_ref.part }} · face {{ led.placement.orient_ref.face }}.</template>
              <template v-else>The red X axis follows the outline of the emitting face. Pick a side face of the LED body to set it yourself.</template>
            </p>
            <div class="orient-row">
              <span class="small orient-label">Nudge</span>
              <label class="mini">x <input type="number" step="0.05" :value="led.placement.offset_mm?.[0] ?? 0" @change="setOffset(led, 0, $event)" /></label>
              <label class="mini">y <input type="number" step="0.05" :value="led.placement.offset_mm?.[1] ?? 0" @change="setOffset(led, 1, $event)" /></label>
              <span class="small muted">mm, along the LED's own X and Y</span>
            </div>
          </div>
        </div>
        <div v-if="modelOf(led)" class="muted small">
          {{ modelOf(led)!.channels.length }} channel{{ modelOf(led)!.channels.length === 1 ? "" : "s" }} ·
          {{ totalFlux(led).toFixed(1) }} lm
        </div>
      </li>
    </ul>
    <p v-if="!leds.length" class="muted center small">No LEDs yet.</p>

    <div v-if="stepPhases.length" class="tab-actions">
      <span class="muted small">{{ leds.length }} LED{{ leds.length === 1 ? "" : "s" }} · {{ totalAll.toFixed(1) }} lm total</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount } from "vue";
import { Check, Copy, RotateCcw, RotateCw, Trash2, X } from "lucide-vue-next";
import type { LedDef } from "../api";
import { useWorkspace } from "../composables/useWorkspace";
import CheckWarnings from "./CheckWarnings.vue";
import PickButton from "./PickButton.vue";
import LedOrientationDiagram from "./library/LedOrientationDiagram.vue";
import { hasRaySet } from "../utils/ledSource";
import { newId } from "../utils/setup";

const ws = useWorkspace();

const leds = computed(() => ws.setup.value?.leds ?? []);
const models = computed(() => Object.values(ws.library.value?.leds ?? {}));
const modelOf = (led: LedDef) => ws.library.value?.leds[led.model];
const totalFlux = (led: LedDef) => (modelOf(led)?.channels ?? []).reduce((a, c) => a + c.flux_lm, 0) * (led.scale ?? 1);
const totalAll = computed(() => leds.value.filter((l) => l.enabled !== false).reduce((a, l) => a + totalFlux(l), 0));
const stepPhases = computed(() => leds.value);

const addActive = computed(() => ws.pick.value?.kind === "led" && ws.pick.value.ledId === "__new__");
function toggleAdd() {
  ws.pick.value = addActive.value ? null : { kind: "led", ledId: "__new__" };
}

const isRepick = (led: LedDef) => ws.pick.value?.kind === "led" && ws.pick.value.ledId === led.id;
function repick(led: LedDef) {
  ws.pick.value = isRepick(led) ? null : { kind: "led", ledId: led.id };
}
const placed = (led: LedDef) => (led.placement.type === "face" ? !!led.placement.part && led.placement.face != null : !!led.placement.origin);
function placementText(led: LedDef) {
  const p = led.placement;
  return p.type === "face" ? `${p.part} · face ${p.face}` : "free position";
}
function set<K extends keyof LedDef>(led: LedDef, key: K, value: LedDef[K]) {
  ws.mutate(() => {
    led[key] = value;
  });
}
function setFlip(led: LedDef, flip: boolean) {
  ws.mutate(() => {
    led.placement.flip = flip;
  });
}
onBeforeUnmount(() => {
  ws.ledHighlight.value = null;
});

// ── orientation of a measured ray set (the dies are not at the centre, so the direction the LED sits in matters) ──
const rayModel = (led: LedDef) => hasRaySet(modelOf(led));
/** The rotation as 0 to 360 degrees. */
const rot = (led: LedDef) => ((Math.round((led.placement.rotation_deg ?? 0) * 100) / 100) % 360 + 360) % 360;
function setRot(led: LedDef, deg: number) {
  const v = Number.isFinite(deg) ? deg : 0;
  ws.mutate(() => {
    led.placement.rotation_deg = ((Math.round(v * 100) / 100) % 360 + 360) % 360;
  });
}
const isOrientPick = (led: LedDef) => ws.pick.value?.kind === "ledOrient" && ws.pick.value.ledId === led.id;
function pickOrient(led: LedDef) {
  ws.pick.value = isOrientPick(led) ? null : { kind: "ledOrient", ledId: led.id };
}
function clearOrient(led: LedDef) {
  ws.mutate(() => {
    delete led.placement.orient_ref;
  });
}
function setOffset(led: LedDef, i: number, e: Event) {
  const v = parseFloat((e.target as HTMLInputElement).value);
  ws.mutate(() => {
    const cur = [...(led.placement.offset_mm ?? [0, 0])];
    cur[i] = Number.isFinite(v) ? v : 0;
    led.placement.offset_mm = cur;
  });
}
function remove(led: LedDef) {
  ws.mutate((s) => {
    s.leds = s.leds.filter((l) => l.id !== led.id);
    for (const st of s.states) for (const k of Object.keys(st.drive)) if (k.startsWith(`${led.id}/`)) delete st.drive[k];
  });
}
function duplicate(led: LedDef) {
  ws.mutate((s) => {
    const id = newId("led", s.leds.map((l) => l.id));
    s.leds.push({ ...JSON.parse(JSON.stringify(led)), id, name: `${led.name} copy` });
  });
}
</script>

<style scoped>
.led-orient { display: flex; gap: 12px; align-items: flex-start; flex-wrap: wrap; margin-top: 6px; padding-top: 8px; border-top: 1px dashed var(--neutral-6, #d4d4d8); }
.orient-controls { display: flex; flex-direction: column; gap: 6px; min-width: 14em; flex: 1; }
.orient-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.orient-label { width: 4.6em; color: var(--neutral-11, #52525b); }
.orient-seg { display: flex; gap: 2px; }
.orient-seg .btn.on { background: var(--accent-3); border-color: var(--accent-7); color: var(--neutral-12); }
.orient-note { margin: 0; max-width: 24em; }
.deg { width: 4.5em; }
.orient-row .mini input { width: 4.5em; }
</style>
