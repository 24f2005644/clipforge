<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'
</script>

<template>
  <div class="min-h-screen">
    <header class="border-b border-slate-200 bg-white">
      <div class="mx-auto flex max-w-6xl items-center gap-3 px-4 py-3">
        <RouterLink to="/" class="flex items-center gap-2 font-bold text-slate-900">
          <img src="/favicon.svg" alt="" class="h-7 w-7" />
          ClipForge
        </RouterLink>
        <span class="hidden text-sm text-slate-500 sm:inline">
          Long video in, short vertical clips out
        </span>
      </div>
    </header>
    <main class="mx-auto max-w-6xl px-4 py-8">
      <RouterView />
    </main>
  </div>
</template>
