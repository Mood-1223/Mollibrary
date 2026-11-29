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

// ---- 主题：「纸上译坊」编辑部落设计 ----
// 浅色 = 暖纸面（米黄纸底 + 墨色正文 + 朱砂accent，出版社工作室质感）
// 深色 = 灯下书房（暖炭底 + 米色文字 + 琥珀accent），不是冷灰蓝。
const vuetify = createVuetify({
  components,
  directives,
  icons: { defaultSet: 'mdi', aliases, sets: { mdi } },
  theme: {
    defaultTheme: localStorage.getItem('molly-theme') || 'light',
    themes: {
      light: {
        dark: false,
        colors: {
          primary: '#b04a2c',        // 朱砂 / 赭石
          secondary: '#3e5c50',      // 松绿
          info: '#38648c',
          success: '#57813d',
          warning: '#a97b12',
          error: '#a4302c',
          surface: '#fdfaf3',        // 卡片纸面
          background: '#f4efe6',     // 暖纸底
          'on-surface': '#2e2921',
          'on-background': '#2e2921',
          'on-primary': '#ffffff',
          'surface-variant': '#f0e7d6',
          'on-surface-variant': '#5d5244',
        },
      },
      dark: {
        dark: true,
        colors: {
          primary: '#d78a5e',
          secondary: '#8fb5a2',
          info: '#8cb2cf',
          success: '#9fc371',
          warning: '#dfae5a',
          error: '#e07a6d',
          surface: '#221c17',
          background: '#181310',
          'on-surface': '#f0e7d8',
          'on-background': '#f0e7d8',
          'on-primary': '#2a1a12',
          'surface-variant': '#2d251e',
          'on-surface-variant': '#c9bca6',
        },
      },
    },
  },
  defaults: {
    VCard: { rounded: 'lg', elevation: 0 },
    VBtn: { rounded: 'lg' },
    VTextField: { variant: 'outlined', density: 'comfortable', color: 'primary' },
    VSelect: { variant: 'outlined', density: 'comfortable', color: 'primary' },
    VCombobox: { variant: 'outlined', density: 'comfortable', color: 'primary' },
    VTextarea: { variant: 'outlined', density: 'comfortable', color: 'primary' },
    VSwitch: { color: 'primary', inset: true },
    VAlert: { rounded: 'lg' },
    VExpansionPanel: { rounded: 'lg' },
    VDialog: { rounded: 'lg' },
  },
})

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', name: 'bookshelf', component: () => import('./views/Bookshelf.vue'), meta: { title: '书库', sub: '选择要翻译的书籍 · 查看目录', icon: 'mdi-bookshelf' } },
    { path: '/task', name: 'task', component: () => import('./views/TaskCenter.vue'), meta: { title: '翻译任务', sub: '模型 · 语言 · 实时进度', icon: 'mdi-translate' } },
    { path: '/schedule', name: 'schedule', component: () => import('./views/Scheduler.vue'), meta: { title: '定时计划', sub: '在指定时间窗口内自动运行', icon: 'mdi-clock-outline' } },
    { path: '/settings', name: 'settings', component: () => import('./views/Settings.vue'), meta: { title: '模型设置', sub: 'API · 默认参数 · 模型验证', icon: 'mdi-cog-outline' } },
    { path: '/docs', name: 'docs', component: () => import('./views/DocumentProcessing.vue'), meta: { title: '文档处理', sub: 'PDF → 智能分析 → 一键 EPUB / AZW3', icon: 'mdi-file-pdf-box' } },
    { path: '/docs/:id/review', name: 'doc-review', component: () => import('./views/DocumentReview.vue'), meta: { title: '人工校正', sub: '逐页比对原文与校正结果', icon: 'mdi-spellcheck' } },
  ],
})

createApp(App).use(vuetify).use(router).mount('#app')
