<script setup lang="ts">
import AppShell from './components/AppShell.vue'
</script>

<template>
  <AppShell>
    <RouterView v-slot="{ Component, route }">
      <Transition name="page-fade" mode="out-in">
        <component :is="Component" :key="route.name === 'document-review' ? route.path : route.name" />
      </Transition>
    </RouterView>
  </AppShell>
</template>
