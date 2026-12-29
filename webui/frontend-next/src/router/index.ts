import { createRouter, createWebHistory } from 'vue-router'
export const router = createRouter({
  history: createWebHistory('/next/'),
  scrollBehavior: to => (to.hash === '#versions' || to.hash === '#translation') ? { el: to.hash, top: 70 } : false,
  routes: [
    { path: '/', name: 'dashboard', component: () => import('../views/DashboardView.vue') },
    { path: '/library', name: 'library', component: () => import('../views/LibraryView.vue') },
    { path: '/library/merge', name: 'book-merge', component: () => import('../views/BookMergeView.vue') },
    { path: '/translate', name: 'translation', component: () => import('../views/TranslationStudioView.vue') },
    { path: '/models', name: 'models', component: () => import('../views/ModelCenterView.vue') },
    { path: '/schedule', name: 'schedule', component: () => import('../views/ScheduleQueueView.vue') },
    { path: '/layout', name: 'layout', component: () => import('../views/LayoutStudioView.vue') },
    { path: '/monitor', name: 'monitor', component: () => import('../views/SystemMonitorView.vue') },
    { path: '/documents', name: 'documents', component: () => import('../views/DocumentsView.vue') },
    { path: '/documents/:id/review', name: 'document-review', component: () => import('../views/DocumentReviewView.vue'), props: true },
    { path: '/settings', name: 'settings', component: () => import('../views/SettingsView.vue') },
    { path: '/books/:name', name: 'book-detail', component: () => import('../views/BookDetailView.vue'), props: true },
    { path: '/:pathMatch(.*)*', redirect: { name: 'dashboard' } },
  ],
})
