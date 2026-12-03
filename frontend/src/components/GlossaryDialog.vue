<template>
  <div class="modal-backdrop" @click.self="$emit('close')">
    <div class="modal gl-modal" role="dialog" aria-label="What the words and units mean">
      <div class="gl-head">
        <h3>What the words and units mean</h3>
        <input ref="search" v-model="query" type="search" class="gl-search" placeholder="Search (for example lux, polar, uniformity)" />
        <span class="spacer" />
        <button class="icon-btn" title="Close" aria-label="Close" @click="$emit('close')"><X :size="18" /></button>
      </div>
      <div class="gl-body">
        <p v-if="!shown.length" class="muted center">Nothing matches “{{ query }}”.</p>
        <section v-for="s in shown" :key="s.title" class="gl-section">
          <h4>{{ s.title }}</h4>
          <p v-if="s.intro" class="muted small">{{ s.intro }}</p>
          <dl class="gl-list">
            <div v-for="t in s.terms" :key="t.name" class="gl-term">
              <dt>{{ t.name }}<span v-if="t.unit" class="gl-unit">{{ t.unit }}</span></dt>
              <dd>{{ t.text }}<span v-if="t.example" class="gl-example"> {{ t.example }}</span></dd>
            </div>
          </dl>
        </section>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { X } from "lucide-vue-next";

const emit = defineEmits<{ close: [] }>();

interface Term {
  name: string;
  unit?: string;
  text: string;
  example?: string;
}
interface Section {
  title: string;
  intro?: string;
  terms: Term[];
}

const SECTIONS: Section[] = [
  {
    title: "How much light",
    intro: "Light is measured in several ways. The same lamp has a different number for each, because each answers a different question.",
    terms: [
      { name: "Lumen", unit: "lm", text: "The total amount of visible light a source gives off, counting how bright it looks to the eye. It does not say where the light goes.", example: "A 200 lm LED puts out 200 lm whether it is a tight spot or a wide wash." },
      { name: "Flux", unit: "lm", text: "Another word for lumens: an amount of light. 'Flux at the exit' is how much light actually comes out of the exit surface. 'Emitted flux' is what the LEDs put in." },
      { name: "Efficiency", unit: "%", text: "The share of the emitted light that comes out of the exit surface. The rest was absorbed by parts, lost through other surfaces or trapped.", example: "70 % means 140 lm out of 200 lm emitted." },
      { name: "Candela", unit: "cd", text: "How strong the light is in one direction: lumens per steradian. A narrow beam has a high candela straight ahead even if its total lumens are modest.", example: "Same lumens squeezed into a smaller cone means more candela." },
      { name: "Steradian", unit: "sr", text: "A unit of 'how wide a cone of directions' is. A whole sphere is about 12.6 sr, a half sphere about 6.3 sr." },
      { name: "Lux", unit: "lm/m²", text: "How much light lands on a surface, per square metre. Brightness of the lit wall or table, as a light meter would read it.", example: "Move the same light twice as far away and lux drops to a quarter." },
      { name: "Illuminance", text: "The formal word for lux: light arriving on a surface." },
      { name: "Luminance (nit)", unit: "cd/m²", text: "How bright a surface looks when you look at it: the light coming off each patch of the surface towards you. It is what a camera or an eye sees on a lit panel." },
      { name: "Exitance", unit: "lm/m²", text: "Light leaving each part of the exit surface in all directions, per square metre. A map of where the surface is brighter or dimmer, whichever way you look." },
      { name: "Radiometric power", unit: "W", text: "Light measured as energy, before the eye's sensitivity is applied. Lumens are watts weighted by how well the eye sees each colour." },
    ],
  },
  {
    title: "Direction of the light",
    intro: "The 'Light by direction' panel describes where the light goes after it leaves the exit surface.",
    terms: [
      { name: "Angle from the normal", unit: "°", text: "0° is straight out of the surface, at a right angle to it. 90° is sliding along the surface. Only 0° to 90° is used, because light leaves on the front side." },
      { name: "Normal", text: "The direction that points straight out of a surface at a right angle." },
      { name: "Azimuth", unit: "°", text: "Which way round the normal you are looking, like a compass. 0° is along the exit's u direction (the red arrow on the exit map), 90° along v (the green arrow)." },
      { name: "Cut through the beam", text: "A slice of the beam along one azimuth, like cutting an apple through its core. The curve for that cut shows how strong the light is at each angle on that line. Comparing cuts shows whether the beam is the same in every direction or stretched." },
      { name: "Polar plot", text: "The beam drawn as a shape around the exit: the line out from the centre is the direction, and how far the curve reaches is the candela in that direction. A tall thin shape is a narrow beam. Its area is not the flux." },
      { name: "Flux in a cone", text: "How many lumens are inside a cone of a given half-angle around the normal. The curve rises to the total flux. Where it is steep, a lot of light is going at those angles." },
      { name: "Half-flux angle", unit: "°", text: "The half-angle of the cone that holds half the exit light. Smaller means a tighter beam." },
      { name: "Light aimed at", unit: "lm", text: "How much of the exit light leaves in the directions another surface (like a wall) covers when seen from the exit. It ignores anything in between and any later bounces." },
      { name: "Mean beam direction", unit: "°", text: "The average direction of all the light. If it is not 0°, the beam leans to one side of the normal." },
      { name: "Light on planes", unit: "lux", text: "A picture of the light on a flat plane square in front of the exit, estimated from the beam's strength in each direction. It treats the exit as a point, so it is best from a few times the exit's size and further. For an exact answer put a receiver there and simulate again." },
    ],
  },
  {
    title: "Colour",
    terms: [
      { name: "True colour view", text: "A picture of the colour the surface would look, with exposure chosen so the brightest part is white. It is not a measurement of brightness." },
      { name: "Colour temperature (CCT)", unit: "K", text: "How warm or cool white light looks. Lower numbers (2700 K) are warm and yellowish, higher numbers (6500 K) are cool and bluish." },
      { name: "Δu′v′ (delta u prime v prime)", text: "How far one colour is from another, on a scale designed so equal numbers look equally different. Below about 0.005 two whites look the same side by side; above about 0.01 most people see a difference.", example: "Colour variation across the surface is measured against the average colour." },
      { name: "Chromaticity plot", text: "The map of colours: each dot is one patch of the surface. A tight cluster means an even colour, a spread means colour shift across the surface." },
    ],
  },
  {
    title: "Even-ness (uniformity)",
    terms: [
      { name: "Min / max", unit: "%", text: "The dimmest part of the surface compared with the brightest. 100 % is perfectly even." },
      { name: "Min / average", unit: "%", text: "The dimmest part compared with the average. Closer to 100 % means fewer dark spots." },
      { name: "Variation (CV)", unit: "%", text: "How much brightness varies across the surface, as a share of the average. Lower is more even." },
      { name: "Hotspot", text: "A spot clearly brighter than the average, for example an LED showing through. Marked on the map with how many times brighter it is." },
      { name: "Selected region", text: "A box or outline you draw on the map, so the statistics use only that area instead of the whole surface." },
      { name: "Marker", text: "A dot you click onto a map. It shows the value there, for screenshots." },
    ],
  },
  {
    title: "Setting up and running",
    terms: [
      { name: "Exit surface", text: "The face where the light is measured as it leaves the part, usually the window of a light pipe or reflector." },
      { name: "Receiver", text: "A surface that measures light arriving on it, such as a wall, or what a viewer sees from a set direction. Light carries on after it." },
      { name: "Viewing cone", unit: "°", text: "The range of angles the luminance map accepts, like a viewer with a narrow field of view. A wider cone counts more of the light; a narrow one only what points nearly at the viewer." },
      { name: "Rays", text: "The simulation follows this many individual packets of light through the model. More rays means smoother, less noisy results and a longer run." },
      { name: "Noise", text: "Grain in the maps from using a finite number of rays. If a map looks speckled or two runs differ slightly, run more rays before reading much into it." },
      { name: "State", text: "A combination of which LEDs are on and how brightly. 'All' is every LED at its set drive; others show one LED at a time." },
      { name: "Drive", text: "How hard an LED is run compared with its rating, which scales its light output." },
      { name: "Design, variant, revision, run", text: "A design is a family of models, a variant a branch of it, a revision a saved version of the CAD and setup, and a run one simulation of a revision." },
    ],
  },
  {
    title: "What light does to a part",
    terms: [
      { name: "Finish", text: "How a surface treats light: mirror, rough, white paint, black, clear and so on. A face override gives one face its own finish." },
      { name: "Material", text: "What the inside of a part is made of: clear plastic, diffusing plastic, glass. It sets how much the light bends, is absorbed or scatters." },
      { name: "Absorption", text: "Light turned into heat. It is lost: it never reaches the exit." },
      { name: "Scattering", text: "Light bounced in random directions inside a material, as in milky or frosted plastic. It spreads the light and softens hotspots, at the cost of some efficiency." },
      { name: "Total internal reflection (TIR)", text: "Light trying to leave clear plastic at a shallow angle is reflected back inside instead of escaping. It is how a light pipe carries light along its length without a coating." },
      { name: "Refraction", text: "Light bending as it passes from one material into another, for example from plastic into air." },
      { name: "Fresnel loss", text: "A small part of the light is always reflected at a clear surface, even when most of it passes through." },
    ],
  },
];

const query = ref("");
const search = ref<HTMLInputElement | null>(null);
const shown = computed(() => {
  const q = query.value.trim().toLowerCase();
  if (!q) return SECTIONS;
  return SECTIONS.map((s) => ({ ...s, terms: s.terms.filter((t) => `${t.name} ${t.unit ?? ""} ${t.text} ${t.example ?? ""}`.toLowerCase().includes(q)) })).filter((s) => s.terms.length);
});

function onKey(e: KeyboardEvent) {
  if (e.key === "Escape") emit("close");
}
onMounted(() => {
  search.value?.focus();
  window.addEventListener("keydown", onKey);
});
onBeforeUnmount(() => window.removeEventListener("keydown", onKey));
</script>

<style scoped>
.gl-modal {
  width: min(1100px, 96vw);
  height: min(900px, 94vh);
  display: flex;
  flex-direction: column;
  padding: 0;
}
.gl-head { display: flex; align-items: center; gap: 12px; padding: 10px 16px; border-bottom: 1px solid var(--neutral-6, #e2e8f0); }
.gl-head h3 { margin: 0; white-space: nowrap; }
.gl-search { flex: 1; max-width: 360px; font: inherit; padding: 4px 8px; }
.gl-body { flex: 1; overflow: auto; padding: 8px 20px 20px; columns: 2 420px; column-gap: 32px; }
.gl-section { break-inside: avoid-column; margin-bottom: 18px; }
.gl-section h4 { margin: 12px 0 4px; font-size: 0.95rem; }
.gl-list { margin: 8px 0 0; }
.gl-term { margin-bottom: 9px; }
.gl-term dt { font-weight: 600; font-size: 0.85rem; }
.gl-unit { margin-left: 6px; font-weight: 400; font-size: 0.75rem; color: var(--neutral-10, #64748b); font-family: ui-monospace, monospace; }
.gl-term dd { margin: 1px 0 0; font-size: 0.82rem; line-height: 1.4; color: var(--neutral-11, #334155); }
.gl-example { color: var(--neutral-10, #64748b); font-style: italic; }
</style>
