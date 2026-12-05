import { createRouter, createWebHistory } from 'vue-router'
import DashboardView from '../views/DashboardView.vue'
import LibraryView from '../views/LibraryView.vue'
import BookDetailView from '../views/BookDetailView.vue'

export const router = createRouter({
  history: createWebHistory('/next/'),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardView },
    { path: '/library', name: 'library', component: LibraryView },
    { path: '/books/:name', name: 'book-detail', component: BookDetailView, props: true },
    { path: '/:pathMatch(.*)*', redirect: { name: 'dashboard' } },
  ],
})
