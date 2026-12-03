<template>
  <PopOut :title="(($attrs.title as string) ?? '')" block>
    <HeatMapBody v-bind="($attrs as any)" />
  </PopOut>
</template>

<script setup lang="ts">
import PopOut from "./PopOut.vue";
import HeatMapBody from "./HeatMapBody.vue";

// A map with a button that opens it in a large window; the drawing and the tools are HeatMapBody (props and events pass straight through).
defineOptions({ inheritAttrs: false });
</script>
