<template>
  <span ref="root" class="exp-help">
    <button type="button" class="exp-help-btn" :aria-expanded="open" title="What do the exposure modes mean?" @click="open = !open"><Info :size="14" /></button>
    <div v-if="open" class="exp-help-card" role="dialog" aria-label="Exposure modes explained">
      <p class="exp-help-lead">Exposure is how bright the picture is made, like the settings of a camera. The modes differ in what the camera is "looking at" when it decides.</p>
      <dl>
        <dt :class="{ cur: modelValue === 'fixed' }">Fixed camera</dt>
        <dd>The camera never changes. A dim room looks dim, a bright LED looks bright, and a very bright LED burns out to white. Use it to judge how things would really look.</dd>
        <dt :class="{ cur: modelValue === 'room' }">Follow the room light</dt>
        <dd>The camera sets itself so a white sheet of paper in the room looks mid-grey. In a bright room the LED glow looks weaker, in a dim room it looks stronger. Use it to see the LED against its surroundings.</dd>
        <dt :class="{ cur: modelValue === 'surfaces' }">Follow the lit surfaces</dt>
        <dd>The camera sets itself so the glowing LED surface looks medium-bright, whatever its real brightness. The room goes dark when the LED is strong. Use it to see the pattern of the glow, not how bright it is.</dd>
      </dl>
      <p class="exp-help-note">The numbers on the results page do not depend on this: only the picture does.</p>
    </div>
  </span>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { Info } from "lucide-vue-next";

defineProps<{ modelValue?: string }>();
const open = ref(false);
const root = ref<HTMLElement | null>(null);

function onDoc(e: MouseEvent) {
  if (open.value && root.value && !root.value.contains(e.target as Node)) open.value = false;
}
function onKey(e: KeyboardEvent) {
  if (e.key === "Escape") open.value = false;
}
onMounted(() => {
  document.addEventListener("mousedown", onDoc);
  document.addEventListener("keydown", onKey);
});
onBeforeUnmount(() => {
  document.removeEventListener("mousedown", onDoc);
  document.removeEventListener("keydown", onKey);
});
</script>

<style scoped>
.exp-help { position: relative; display: inline-flex; align-items: center; }
.exp-help-btn { display: inline-flex; align-items: center; justify-content: center; padding: 2px; border: 0; background: transparent; color: inherit; opacity: 0.7; cursor: pointer; border-radius: 50%; }
.exp-help-btn:hover, .exp-help-btn[aria-expanded="true"] { opacity: 1; }
.exp-help-card { position: absolute; top: 100%; left: 0; z-index: 50; width: 300px; max-width: 80vw; margin-top: 6px; padding: 10px 12px; font-size: 12px; line-height: 1.4; text-align: left; white-space: normal; background: var(--surface, #fff); color: var(--text, #222); border: 1px solid var(--border, #ccc); border-radius: 8px; box-shadow: 0 6px 20px rgba(0, 0, 0, 0.25); }
.exp-help-card p { margin: 0 0 8px; }
.exp-help-card dl { margin: 0; }
.exp-help-card dt { font-weight: 600; margin-top: 6px; }
.exp-help-card dt.cur::after { content: " (selected)"; font-weight: 400; opacity: 0.7; }
.exp-help-card dd { margin: 2px 0 0; }
.exp-help-note { margin: 8px 0 0 !important; opacity: 0.75; }
</style>
