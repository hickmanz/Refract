<template>
  <div class="form-grid">
    <label class="field"><span>Name</span><input v-model="doc.name" :disabled="readonly" /></label>

    <div class="field">
      <span>Emitting area (mm)</span>
      <div class="inline">
        <select :value="doc.emitter?.shape ?? 'rect'" :disabled="readonly" @change="setShape(($event.target as HTMLSelectElement).value)">
          <option value="point">Point</option>
          <option value="rect">Rectangle</option>
          <option value="disc">Disc</option>
        </select>
        <template v-if="(doc.emitter?.shape ?? 'rect') === 'rect'">
          <input type="number" step="0.1" min="0.01" :value="doc.emitter?.size?.[0] ?? 1" :disabled="readonly" @input="setSize(0, $event)" />
          <span>×</span>
          <input type="number" step="0.1" min="0.01" :value="doc.emitter?.size?.[1] ?? 1" :disabled="readonly" @input="setSize(1, $event)" />
        </template>
        <template v-else-if="doc.emitter?.shape === 'disc'">
          <input type="number" step="0.1" min="0.01" :value="doc.emitter?.size?.[0] ?? 1" :disabled="readonly" @input="setSize(0, $event)" />
          <span>diameter</span>
        </template>
      </div>
    </div>

    <div v-for="(ch, i) in doc.channels" :key="i" class="channel-card">
      <div class="channel-head">
        <strong>Channel {{ i + 1 }}</strong>
        <span class="muted small">A channel is one emitter in the package (e.g. the blue die, or the whole white LED). RGB LEDs have three; drive them separately in States.</span>
        <button v-if="doc.channels.length > 1 && !readonly" class="icon-btn" title="Remove channel" @click="doc.channels.splice(i, 1)"><X :size="14" /></button>
      </div>
      <div class="inline">
        <label class="field narrow"><span>Id</span><input v-model="ch.id" :disabled="readonly" /></label>
        <label class="field"><span>Name</span><input v-model="ch.name" :disabled="readonly" /></label>
        <label class="field narrow">
          <span>Flux (lm)</span>
          <input v-model.number="ch.flux_lm" type="number" step="0.1" min="0" :disabled="readonly" />
        </label>
      </div>

      <div class="field">
        <span>Colour (spectrum)</span>
        <select :value="ch.spectrum.type" :disabled="readonly" @change="setSpectrum(ch, ($event.target as HTMLSelectElement).value)">
          <option value="phosphor_white">White LED by colour temperature</option>
          <option value="gaussian">Single colour: peak wavelength and width</option>
          <option value="table">Measured spectrum (table)</option>
        </select>
        <div v-if="ch.spectrum.type === 'phosphor_white'" class="inline">
          <label class="mini">CCT (K) <input v-model.number="ch.spectrum.cct" type="number" step="100" min="2000" max="10000" :disabled="readonly" /></label>
        </div>
        <div v-else-if="ch.spectrum.type === 'gaussian'" class="inline">
          <label class="mini">Peak (nm) <input v-model.number="ch.spectrum.peak" type="number" step="1" min="380" max="780" :disabled="readonly" /></label>
          <label class="mini">FWHM (nm) <input v-model.number="ch.spectrum.fwhm" type="number" step="1" min="5" max="200" :disabled="readonly" /></label>
        </div>
        <textarea
          v-else-if="ch.spectrum.type === 'table'"
          class="table-area"
          rows="5"
          :value="pairsText(ch.spectrum.lambda, ch.spectrum.values)"
          :disabled="readonly"
          placeholder="wavelength nm, relative power"
          @change="setPairs(ch.spectrum, 'lambda', 'values', $event)"
        />
      </div>

      <div class="field">
        <span>Light source data</span>
        <select :value="ch.source ? 'rays' : 'pattern'" :disabled="readonly" @change="setSourceKind(ch, ($event.target as HTMLSelectElement).value)">
          <option value="pattern">Datasheet: angular distribution</option>
          <option value="rays">Measured ray set (text or LightTools file)</option>
        </select>
        <div v-if="ch.source" class="ray-source">
          <div v-if="ch.source.count" class="ray-summary">
            <RaySourceMap v-if="ch.source.map" :source="ch.source" :color="channelColor(ch)" />
            <p class="small">
              <strong>{{ ch.source.filename || "ray set" }}</strong>{{ ch.source.format === "lighttools" ? " (LightTools binary)" : "" }}:
              {{ ch.source.count.toLocaleString() }} rays, {{ ch.source.hasWavelength ? "wavelength per ray" : "no wavelengths, uses the colour above" }}.
              <template v-if="ch.source.spot">
                Brightest spot at x {{ ch.source.spot[0].toFixed(2) }}, y {{ ch.source.spot[1].toFixed(2) }} mm; 90 % of the flux starts within
                {{ (2 * ch.source.footprint!.half[0]).toFixed(1) }} × {{ (2 * ch.source.footprint!.half[1]).toFixed(1) }} mm.
              </template>
              <template v-else>Source size {{ ch.source.extentMm.map((v) => v.toFixed(2)).join(" × ") }} mm.</template>
              {{ (ch.source.backwardFraction * 100).toFixed(1) }} % of the flux travels backwards (ignored).
              <template v-if="ch.source.droppedFraction">
                {{ (ch.source.droppedFraction * 100).toFixed(1) }} % of the flux ({{ (ch.source.droppedRays ?? 0).toLocaleString() }} rays) started more than 3 mm from the axis and was left out.
              </template>
              <template v-if="ch.source.headerFlux">File flux total {{ ch.source.headerFlux.toPrecision(4) }} (unit unknown, not used; the channel flux above is).</template>
            </p>
          </div>
          <p v-else class="muted small">No file loaded yet.</p>
          <label v-if="!readonly" class="btn small file-btn">
            <Upload :size="14" /> {{ ch.source.count ? "Replace file" : "Choose ray file" }}
            <input type="file" accept=".txt,.dat,.csv,.src,.ray,text/plain,application/octet-stream" hidden @change="loadRays(ch, $event)" />
          </label>
          <p class="muted small">
            A LightTools binary ray file (.ray) is read as it is. A text file has one ray per line: x y z l m n flux [wavelength nm]. Position in mm relative to the LED's
            own origin (z along the emission axis), direction cosines l m n. Flux in the channel is the total of the forward rays. Other binary and XML vendor files
            (TM-25, Zemax DAT) must be exported to text first.
          </p>
        </div>
      </div>

      <div v-if="!ch.source" class="field">
        <span>Angular distribution</span>
        <select :value="ch.pattern.type" :disabled="readonly" @change="setPattern(ch, ($event.target as HTMLSelectElement).value)">
          <option value="half_angle">By half-intensity angle (datasheet viewing angle)</option>
          <option value="lambertian">Cosine power</option>
          <option value="table">Polar table (angle, relative intensity)</option>
        </select>
        <div v-if="ch.pattern.type === 'half_angle'" class="inline">
          <label class="mini">Half-intensity angle ±(°) <input v-model.number="ch.pattern.half_angle_deg" type="number" step="1" min="5" max="89" :disabled="readonly" /></label>
          <span class="muted small">A datasheet 120° viewing angle is ±60° here.</span>
        </div>
        <div v-else-if="ch.pattern.type === 'lambertian'" class="inline">
          <label class="mini">Exponent <input v-model.number="ch.pattern.exponent" type="number" step="0.1" min="0" :disabled="readonly" /></label>
          <span class="muted small">1 = Lambertian (±60° half intensity)</span>
        </div>
        <textarea
          v-else-if="ch.pattern.type === 'table'"
          class="table-area"
          rows="6"
          :value="pairsText(ch.pattern.angles, ch.pattern.intensity)"
          :disabled="readonly"
          placeholder="angle from axis in degrees, relative intensity"
          @change="setPairs(ch.pattern, 'angles', 'intensity', $event)"
        />
      </div>
    </div>
    <button v-if="!readonly" class="btn small" @click="addChannel"><Plus :size="14" /> Add channel</button>

    <div v-if="!readonly" class="field">
      <span>Import several ray files at once</span>
      <label class="btn small file-btn">
        <Upload :size="14" /> Choose the R, G, B files…
        <input type="file" multiple accept=".txt,.dat,.csv,.src,.ray,text/plain,application/octet-stream" hidden @change="loadMany($event)" />
      </label>
      <span class="muted small">
        Each file goes to the channel named in brackets in its file name, for example <code>…-(R)-….ray</code> to the channel with id R. The files are read one after
        the other. Afterwards the set is centred on the middle of the dies (see below).
      </span>
      <p v-if="rayError" class="error small" style="white-space: pre-line">{{ rayError }}</p>
      <p v-if="importNote" class="muted small">{{ importNote }}</p>
    </div>

    <div v-if="rayChannels.length" class="field ray-position">
      <span>Where the measured sources sit</span>
      <div class="ray-position-body">
        <LedOrientationDiagram :model="doc" :placed="false" :size="150" />
        <div class="ray-position-fields">
          <div class="inline">
            <label class="mini">Shift x (mm) <input type="number" step="0.01" :value="sharedShift[0]" :disabled="readonly" @change="setShift(0, $event)" /></label>
            <label class="mini">Shift y (mm) <input type="number" step="0.01" :value="sharedShift[1]" :disabled="readonly" @change="setShift(1, $event)" /></label>
          </div>
          <div v-if="!readonly" class="inline">
            <button class="btn small" title="Put the middle of the dies at the LED's origin (the centre of the face the LED is placed on)" @click="recentre"><Crosshair :size="14" /> Centre on the dies</button>
            <button class="btn small" @click="setShiftBoth(0, 0)">No shift</button>
          </div>
          <p class="muted small">
            The measured rays are positioned relative to the origin of the measurement, which is rarely the centre of the package. The shift is subtracted from every ray
            position and is the same for all channels, so the distance between the dies is kept. The LED's origin is the centre of the face it is placed on, so
            place it on the top face of the package.
          </p>
        </div>
      </div>
    </div>

    <label class="field"><span>Notes</span><textarea v-model="doc.notes" rows="2" :disabled="readonly" /></label>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { Crosshair, Plus, Upload, X } from "lucide-vue-next";
import { api } from "../../api";
import type { LedChannel, LedModel, RayImportInfo } from "../../api";
import { nmToHex, peakNm } from "../../utils/ledSource";
import LedOrientationDiagram from "./LedOrientationDiagram.vue";
import RaySourceMap from "./RaySourceMap.vue";

const props = defineProps<{ doc: LedModel; readonly?: boolean }>();

const channelColor = (ch: LedChannel) => nmToHex(peakNm(ch.spectrum));
/** Channels that have a measured ray set loaded. */
const rayChannels = computed(() => props.doc.channels.filter((c) => c.source?.type === "rays" && c.source.count));
/** One shift for the whole LED: the same for every channel, so the distance between the dies is kept. */
const sharedShift = computed<number[]>(() => rayChannels.value[0]?.source?.shift ?? [0, 0]);
const round2 = (v: number) => Math.round(v * 100) / 100;
function setShiftBoth(x: number, y: number) {
  for (const c of props.doc.channels) if (c.source?.type === "rays") c.source.shift = [x, y];
}
function setShift(i: number, e: Event) {
  const v = parseFloat((e.target as HTMLInputElement).value);
  const cur = [...sharedShift.value];
  cur[i] = Number.isFinite(v) ? v : 0;
  setShiftBoth(cur[0], cur[1]);
}
/** The middle of the dies (the mean of the channels' flux centroids) goes to the LED's origin. */
function recentre() {
  const cs = rayChannels.value.map((c) => c.source!.centroid).filter((c): c is number[] => !!c);
  if (!cs.length) return;
  setShiftBoth(round2(cs.reduce((a, c) => a + c[0], 0) / cs.length), round2(cs.reduce((a, c) => a + c[1], 0) / cs.length));
}

function setShape(shape: string) {
  props.doc.emitter = { shape, size: shape === "point" ? [] : shape === "disc" ? [1] : [1.6, 1.6] };
}
function setSize(i: number, e: Event) {
  const v = parseFloat((e.target as HTMLInputElement).value);
  const em = props.doc.emitter ?? { shape: "rect", size: [1, 1] };
  const size = [...(em.size ?? [])];
  size[i] = Number.isFinite(v) ? v : 1;
  props.doc.emitter = { ...em, size };
}
function setSpectrum(ch: LedChannel, t: string) {
  if (t === "phosphor_white") ch.spectrum = { type: t, cct: 5000 };
  else if (t === "gaussian") ch.spectrum = { type: t, peak: 525, fwhm: 30 };
  else ch.spectrum = { type: t, lambda: [450, 550, 650], values: [1, 1, 1] };
}
function setPattern(ch: LedChannel, t: string) {
  if (t === "half_angle") ch.pattern = { type: t, half_angle_deg: 60 };
  else if (t === "lambertian") ch.pattern = { type: t, exponent: 1 };
  else ch.pattern = { type: t, angles: [0, 30, 60, 90], intensity: [1, 0.85, 0.5, 0] };
}
function pairsText(a: unknown, b: unknown): string {
  if (!Array.isArray(a) || !Array.isArray(b)) return "";
  return a.map((x, i) => `${x}, ${b[i]}`).join("\n");
}
function setPairs(obj: Record<string, unknown>, ka: string, kb: string, e: Event) {
  const xs: number[] = [];
  const ys: number[] = [];
  for (const line of (e.target as HTMLTextAreaElement).value.split(/\r?\n/)) {
    const m = line.split(/[,;\s\t]+/).filter(Boolean).map(Number);
    if (m.length >= 2 && m.every(Number.isFinite)) {
      xs.push(m[0]);
      ys.push(m[1]);
    }
  }
  obj[ka] = xs;
  obj[kb] = ys;
}
const rayError = ref("");
function setSourceKind(ch: LedChannel, kind: string) {
  rayError.value = "";
  if (kind === "rays") ch.source = { type: "rays", file: "", count: 0, hasWavelength: false, extentMm: [0, 0, 0], backwardFraction: 0 };
  else delete ch.source;
}
const importNote = ref("");
/** Store an imported ray set in a channel; it takes the shift the other channels already have. */
function applyInfo(ch: LedChannel, name: string, info: RayImportInfo) {
  const shift = props.doc.channels.find((c) => c !== ch && c.source?.type === "rays" && c.source.count)?.source?.shift ?? [0, 0];
  ch.source = {
    type: "rays",
    file: info.file,
    filename: name,
    count: info.count,
    hasWavelength: info.hasWavelength,
    extentMm: info.extentMm,
    backwardFraction: info.backwardFraction,
    angles: info.angles,
    intensity: info.intensity,
    format: info.format,
    headerFlux: info.headerFlux,
    droppedRays: info.droppedRays,
    droppedFraction: info.droppedFraction,
    spot: info.spot,
    centroid: info.centroid,
    footprint: info.footprint,
    map: info.map,
    shift: [...shift],
  };
  if (info.spectrum) ch.spectrum = info.spectrum;
}
async function loadRays(ch: LedChannel, e: Event) {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  rayError.value = "";
  importNote.value = "";
  try {
    applyInfo(ch, file.name, await api.importRays(file));
  } catch (err) {
    rayError.value = (err as Error).message;
  }
}
const KNOWN_CHANNELS: Record<string, { name: string; peak: number; fwhm: number }> = {
  R: { name: "Red", peak: 630, fwhm: 20 },
  G: { name: "Green", peak: 525, fwhm: 35 },
  B: { name: "Blue", peak: 465, fwhm: 25 },
};
/** Several files at once: each goes to the channel named in brackets in its file name, (R) (G) (B). One file after the other (they are big). */
async function loadMany(e: Event) {
  const input = e.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = "";
  if (!files.length) return;
  rayError.value = "";
  importNote.value = "";
  const errors: string[] = [];
  const done: string[] = [];
  const created: string[] = [];
  for (const file of files) {
    const label = /\(([^)]+)\)/.exec(file.name)?.[1]?.trim();
    if (!label) {
      errors.push(`${file.name}: no channel name in brackets, such as (R), in the file name. Choose this file in its channel instead.`);
      continue;
    }
    let ch = props.doc.channels.find((c) => c.id.toLowerCase() === label.toLowerCase());
    if (!ch) {
      const known = KNOWN_CHANNELS[label.toUpperCase()];
      if (!known) {
        errors.push(`${file.name}: this LED has no channel with id "${label}".`);
        continue;
      }
      // a fresh LED still has its single empty default channel: use it for the first file
      const spare = props.doc.channels.length === 1 && !props.doc.channels[0].source ? props.doc.channels[0] : undefined;
      if (spare) {
        spare.id = label.toUpperCase();
        spare.name = known.name;
        spare.spectrum = { type: "gaussian", peak: known.peak, fwhm: known.fwhm };
        ch = spare;
      } else {
        ch = { id: label.toUpperCase(), name: known.name, flux_lm: 1, spectrum: { type: "gaussian", peak: known.peak, fwhm: known.fwhm }, pattern: { type: "lambertian", exponent: 1 } };
        props.doc.channels.push(ch);
        ch = props.doc.channels[props.doc.channels.length - 1];
      }
      created.push(ch.id);
    }
    try {
      applyInfo(ch, file.name, await api.importRays(file));
      done.push(ch.id);
    } catch (err) {
      errors.push(`${file.name}: ${(err as Error).message}`);
    }
  }
  if (done.length > 1) recentre();
  rayError.value = errors.join("\n");
  if (done.length) {
    const s = sharedShift.value;
    importNote.value =
      `Imported ${done.join(", ")}.` +
      (done.length > 1 ? ` The set is centred on the middle of the dies (shift ${s[0].toFixed(2)}, ${s[1].toFixed(2)} mm).` : "") +
      (created.length ? ` Channel ${created.join(", ")} was added: set its flux (lm).` : "");
  }
}
function addChannel() {
  const n = props.doc.channels.length + 1;
  props.doc.channels.push({ id: `C${n}`, name: `Channel ${n}`, flux_lm: 5, spectrum: { type: "gaussian", peak: 525, fwhm: 30 }, pattern: { type: "half_angle", half_angle_deg: 60 } });
}
</script>

<style scoped>
.ray-summary { display: flex; gap: 10px; align-items: flex-start; }
.ray-summary p { margin: 0; }
.ray-position-body { display: flex; gap: 14px; align-items: flex-start; flex-wrap: wrap; }
.ray-position-fields { display: flex; flex-direction: column; gap: 8px; max-width: 26em; }
</style>
