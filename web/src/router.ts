import { createRouter, createWebHistory } from 'vue-router'
import HomeView from './views/HomeView.vue'
import JobView from './views/JobView.vue'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'home', component: HomeView },
    { path: '/jobs/:id', name: 'job', component: JobView, props: true },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})
