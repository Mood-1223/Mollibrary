import { createApp } from 'vue'
import { createRouter, createWebHashHistory } from 'vue-router'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { aliases, mdi } from 'vuetify/iconsets/mdi'
import 'vuetify/styles'
import '@mdi/font/css/materialdesignicons.css'
import App from './App.vue'
import './globals.css'

// Vuetify 主题：浅色 / 深色双色板
const vuetify = createVuetify({
  components,
  directives,
  icons: { defaultSet: 'mdi', aliases, sets: { mdi } },
  theme: {
    defaultTheme: localStorage.getItem('molly-theme') || 'dark',
    themes: {
      light: {
        dark: false,
        colors: {
          primary: '#3c96ca',
          secondary: '#2f86bd',
          info: '#03c9d7',
          success: '#00c853',
          warning: '#ffc107',
          error: '#f44336',
          surface: '#ffffff',
          background: '#eef2f6',
          'on-surface': '#1b1c1d',
          'on-background': '#1b1c1d',
          'surface-variant': '#e8f3fa',
        },
      },
      dark: {
        dark: true,
        colors: {
          primary: '#5ba4d4',
          secondary: '#4a95c4',
          info: '#03c9d7',
          success: '#52c41a',
          warning: '#faad14',
          error: '#ff4d4f',
          surface: '#242424',
          background: '#1a1a1a',
          'on-surface': '#e8eaed',
          'on-background': '#e8eaed',
          'surface-variant': '#1a2e3d',
        },
      },
    },
  },
  defaults: {
    VCard: { rounded: 'lg', elevation: 1 },
    VBtn: { rounded: 'lg', variant: 'flat' },
    VTextField: { variant: 'outlined', density: 'comfortable', color: 'primary' },
    VSelect: { variant: 'outlined', density: 'comfortable', color: 'primary' },
    VCombobox: { variant: 'outlined', density: 'comfortable', color: 'primary' },
    VTextarea: { variant: 'outlined', density: 'comfortable', color: 'primary' },
    VSwitch: { color: 'primary', inset: true },
  },
})

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', name: 'bookshelf', component: () => import('./views/Bookshelf.vue'), meta: { title: '书库', sub: '选择要翻译的书籍 · 查看目录', icon: 'mdi-bookshelf' } },
    { path: '/task', name: 'task', component: () => import('./views/TaskCenter.vue'), meta: { title: '翻译任务', sub: '模型 · 语言 · 实时进度', icon: 'mdi-translate' } },
    { path: '/schedule', name: 'schedule', component: () => import('./views/Scheduler.vue'), meta: { title: '定时计划', sub: '在指定时间窗口内自动运行', icon: 'mdi-clock-outline' } },
    { path: '/settings', name: 'settings', component: () => import('./views/Settings.vue'), meta: { title: '模型设置', sub: 'API · 默认参数 · 连接测试', icon: 'mdi-cog-outline' } },
    { path: '/docs', name: 'docs', component: () => import('./views/DocumentProcessing.vue'), meta: { title: '文档处理', sub: 'PDF → OCR → 校正 → EPUB / AZW3', icon: 'mdi-file-pdf-box' } },
    { path: '/docs/:id/review', name: 'doc-review', component: () => import('./views/DocumentReview.vue'), meta: { title: '人工校正', sub: '逐页比对原文与校正结果', icon: 'mdi-spellcheck' } },
  ],
})

createApp(App).use(vuetify).use(router).mount('#app')
