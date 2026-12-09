<script setup lang="ts">
import AppShell from './components/AppShell.vue'
</script>

<template>
  <AppShell>
    <RouterView v-slot="{ Component, route }">
      <component :is="Component" :key="route.name === 'document-review' ? route.path : route.name" />
    </RouterView>
  </AppShell>
</template>
