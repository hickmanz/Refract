<template><slot /></template>

<script setup lang="ts">
import { provide } from "vue";

// what is drawn inside an enlarged view knows it is there (no second button, charts take the height of the window)
provide("inPopout", true);
</script>
