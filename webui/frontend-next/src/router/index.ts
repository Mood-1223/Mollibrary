import { createRouter, createWebHistory } from 'vue-router'
import DashboardView from '../views/DashboardView.vue'
import LibraryView from '../views/LibraryView.vue'
import BookDetailView from '../views/BookDetailView.vue'
import TranslationStudioView from '../views/TranslationStudioView.vue'
import ModelCenterView from '../views/ModelCenterView.vue'
import ScheduleQueueView from '../views/ScheduleQueueView.vue'
import LayoutStudioView from '../views/LayoutStudioView.vue'

export const router = createRouter({
  history: createWebHistory('/next/'),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardView },
    { path: '/library', name: 'library', component: LibraryView },
    { path: '/translate', name: 'translation', component: TranslationStudioView },
    { path: '/models', name: 'models', component: ModelCenterView },
    { path: '/schedule', name: 'schedule', component: ScheduleQueueView },
    { path: '/layout', name: 'layout', component: LayoutStudioView },
    { path: '/books/:name', name: 'book-detail', component: BookDetailView, props: true },
    { path: '/:pathMatch(.*)*', redirect: { name: 'dashboard' } },
  ],
})
