import { createApp } from 'vue'
import { createRouter, createWebHashHistory } from 'vue-router'
import App from './App.vue'
import './style.css'

const routes = [
  { path: '/', name: 'bookshelf', component: () => import('./views/Bookshelf.vue'), meta: { title: '书库', sub: '选择要翻译的书籍 · 查看目录' } },
  { path: '/task', name: 'task', component: () => import('./views/TaskCenter.vue'), meta: { title: '翻译任务', sub: '模型 · 语言 · 实时进度' } },
  { path: '/schedule', name: 'schedule', component: () => import('./views/Scheduler.vue'), meta: { title: '定时计划', sub: '在指定时间窗口内自动运行' } },
  { path: '/settings', name: 'settings', component: () => import('./views/Settings.vue'), meta: { title: '模型设置', sub: '供应商 · API · 默认参数' } },
]

const router = createRouter({ history: createWebHashHistory(), routes })

createApp(App).use(router).mount('#app')
