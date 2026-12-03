<template>
  <div class="popout" :class="{ block }">
    <button v-if="!inside" type="button" class="popout-btn" title="Open bigger" aria-label="Open bigger" @click="open = true"><Maximize2 :size="13" /></button>
    <slot />
    <Teleport to="body">
      <div v-if="open" class="modal-backdrop" @click.self="open = false">
        <div class="modal pop-modal" role="dialog" :aria-label="title || 'Enlarged view'">
          <div class="pop-head">
            <strong>{{ title }}</strong>
            <span class="spacer" />
            <button class="icon-btn" title="Close (Esc)" aria-label="Close" @click="open = false"><X :size="18" /></button>
          </div>
          <div class="pop-body">
            <PopContext><slot /></PopContext>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { inject, onBeforeUnmount, ref, watch } from "vue";
import { Maximize2, X } from "lucide-vue-next";
import PopContext from "./PopContext.vue";

withDefaults(defineProps<{ title?: string; block?: boolean }>(), { title: "", block: false });
const open = ref(false);
// inside an enlarged view there is no second button
const inside = inject<boolean>("inPopout", false);

function onKey(e: KeyboardEvent) {
  if (e.key === "Escape") {
    open.value = false;
    e.stopPropagation();
  }
}
watch(open, (v) => {
  if (v) window.addEventListener("keydown", onKey, true);
  else window.removeEventListener("keydown", onKey, true);
});
onBeforeUnmount(() => window.removeEventListener("keydown", onKey, true));
</script>

<style>
.popout { position: relative; }
.popout.block { display: block; }
.popout-btn {
  position: absolute;
  top: 2px;
  right: 2px;
  z-index: 3;
  display: inline-flex;
  padding: 3px;
  border: 1px solid var(--neutral-5, #cbd5e1);
  border-radius: 4px;
  background: var(--neutral-2, #fff);
  color: var(--neutral-10, #64748b);
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.12s;
}
.popout:hover > .popout-btn, .popout-btn:focus-visible { opacity: 1; }
.popout-btn:hover { color: var(--neutral-12, #0f172a); background: var(--neutral-3, #f1f5f9); }
.pop-modal { width: min(1500px, 97vw); height: min(940px, 95vh); display: flex; flex-direction: column; padding: 0; }
.pop-head { display: flex; align-items: center; gap: 12px; padding: 8px 14px; border-bottom: 1px solid var(--neutral-6, #e2e8f0); }
.pop-body { flex: 1; overflow: auto; padding: 14px 18px; }
.pop-body .data-table { font-size: 0.95rem; }
.pop-body .heatmap { max-width: 1200px; margin: 0 auto; }
.pop-body .ang-polar { max-width: min(80vh, 100%); }
</style>
