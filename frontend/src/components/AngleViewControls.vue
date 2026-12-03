<template>
  <div class="angle-controls">
    <div v-if="chips" class="ang-bar">
      <span class="muted">Cuts through the beam:</span>
      <span class="chip-row">
        <button v-for="p in PLANES" :key="p" type="button" class="chip-btn" :class="{ on: view.planes.includes(p) }" :title="`A cut ${p}° round from the exit's u direction`" @click="togglePlane(p)">{{ p === 0 ? "0° (u)" : p === 90 ? "90° (v)" : p + "°" }}</button>
      </span>
    </div>
    <div class="ang-opts">
      <label title="The beam's shape in each chosen cut, standing at the exit: how far it reaches is the intensity in that direction"><input v-model="view.show3dPlanes" type="checkbox" /> beam shape in the cuts</label>
      <label title="Rings round the surface normal, each labelled with the flux inside it"><input v-model="view.showCones" type="checkbox" /> angle cones</label>
      <label title="An arrow along the average direction of the light"><input v-model="view.showBeam" type="checkbox" /> beam direction</label>
      <label title="The light that falls on flat planes in front of the exit (an estimate)"><input v-model="view.showPlaneMaps" type="checkbox" /> light on planes</label>
    </div>
    <div v-if="view.showCones || view.showPlaneMaps" class="ang-opts">
      <label v-if="view.showCones">cone angles (°) <input type="text" :value="view.coneAngles.join(', ')" @change="setCones(($event.target as HTMLInputElement).value)" /></label>
      <label v-if="view.showPlaneMaps">plane distances (mm) <input type="text" :value="view.planeDistances.join(', ')" @change="setDistances(($event.target as HTMLInputElement).value)" /></label>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useAngularView } from "../composables/useAngularView";

withDefaults(defineProps<{ chips?: boolean }>(), { chips: false });
const view = useAngularView();
const PLANES = [0, 45, 90, 135];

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
</script>
