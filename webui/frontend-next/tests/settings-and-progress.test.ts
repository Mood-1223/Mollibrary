// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import SettingsView from '../src/views/SettingsView.vue'
import TaskProgressPanel from '../src/components/TaskProgressPanel.vue'
import { i18n } from '../src/i18n'
import type { AppConfig, TaskStatus } from '../src/api'

const { mockApi, mockDocApi } = vi.hoisted(() => {
  const baseConfig: AppConfig = {
    cloud: { api_base: 'https://api.openai.com/v1', model_name: 'gpt-4o-mini', api_key: '****', api_key_set: true, api_style: 'auto' },
    local: { available: false, active: false, api_base: '', model_name: '', device_label: '', verified_at: '', healthy: false, probe: '' },
    model_source: 'cloud',
    api_key: '****',
    api_key_set: true,
    api_style: 'openai',
    language: 'zh-hans',
    source_language: 'auto',
    temperature: 1,
    translation_profile: 'standard',
    max_segment_chars: 320,
    single_sentence: false,
    single_translate: false,
    translation_first: false,
    glossary: false,
    use_context: false,
    translate_tags: 'p',
    translation_style: '',
    prompt: '',
    proxy: '',
    output_naming_style: 'en',
  }
  return {
    mockApi: {
      info: vi.fn(async () => ({
        version: '1.0', books_dir: '/books', runs_dir: '/runs', python: '3.12',
        time: '2026-01-01', timezone: 'UTC', local_open: true, calibre: { available: true, version: '8.0' },
      })),
      config: vi.fn(async () => ({ ...baseConfig })),
      saveConfig: vi.fn(async (patch: Partial<AppConfig>) => ({ ...baseConfig, ...patch })),
      renameOutputs: vi.fn(async (style: 'en' | 'mixed' | 'zh') => ({
        ok: true, style, renamed: 4, skipped: [], changes: [],
      })),
      cache: vi.fn(async () => ({ books: [], grand_total: 0 })),
      localModelHealth: vi.fn(async () => ({
        available: false, healthy: false, probe: '', models: [], hint: '',
      })),
      tailscaleAccess: vi.fn(async () => ({
        enabled: false, active: false, supported: true, editable: false, url: null,
      })),
    },
    mockDocApi: {
      info: vi.fn(async () => ({ pymupdf: true, rapidocr: true, onnxruntime: true, tesseract: false })),
    },
  }
})

vi.mock('../src/api', () => ({
  api: mockApi,
  documentApi: mockDocApi,
}))

beforeEach(() => {
  setActivePinia(createPinia())
  i18n.global.locale.value = 'en'
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('SettingsView translation defaults & output naming', () => {
  it('switches naming plan to Plan C, saves translation settings, and renames existing outputs', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/settings', component: SettingsView },
        { path: '/:pathMatch(.*)*', component: { template: '<div />' } },
      ],
    })
    await router.push('/settings')
    await router.isReady()

    const wrapper = mount(SettingsView, {
      global: { plugins: [i18n, createPinia(), router] },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('Plan B · English tags (default)')
    expect(wrapper.text()).toContain('[ja-zh][ruby-s] 书名.epub')

    const planCBtn = wrapper.findAll('button').find((b) => b.text().includes('Plan C · Chinese tags'))
    expect(planCBtn).toBeTruthy()
    await planCBtn!.trigger('click')

    const seg160 = wrapper.findAll('button').find((b) => b.text().trim() === '160')
    expect(seg160).toBeTruthy()
    await seg160!.trigger('click')

    const saveBtn = wrapper.findAll('button').find((b) => b.text().includes('Save translation & naming settings'))
    expect(saveBtn).toBeTruthy()
    await saveBtn!.trigger('click')
    await flushPromises()

    expect(mockApi.saveConfig).toHaveBeenCalledWith(expect.objectContaining({
      output_naming_style: 'zh',
      max_segment_chars: 160,
    }))

    const renameBtn = wrapper.findAll('button').find((b) => b.text().includes('Rename existing library outputs'))
    expect(renameBtn).toBeTruthy()
    await renameBtn!.trigger('click')
    await flushPromises()

    expect(mockApi.renameOutputs).toHaveBeenCalledWith('zh')
    expect(wrapper.text()).toContain('Renamed 4 existing output files')
  })
})

describe('TaskProgressPanel visualization', () => {
  it('renders pipeline stages, remaining count, SVG sparkline chart, and latest log', () => {
    const status: TaskStatus = {
      state: 'running',
      stage: 'ruby',
      stage_detail: '[ja-zh][ruby-s] norwegian.epub',
      plan: { trial: false, ja_ruby: true, auto_export_azw3: true },
      pid: 123,
      book: 'norwegian.epub',
      resume_used: false,
      started_at: Math.floor(Date.now() / 1000) - 95,
      finished_at: null,
      done: 45,
      total: 100,
      pct: 45.0,
      rate: 0.5,
      speed: 30,
      eta: '00:01:50',
      exit_code: null,
      started_by_scheduler: false,
      run_id: 'r1',
      error_summary: null,
      cause: null,
      log_path: null,
    }
    const wrapper = mount(TaskProgressPanel, {
      props: {
        status,
        connected: true,
        history: [
          { t: 1000, done: 10, pct: 10, speed: 24 },
          { t: 1030, done: 25, pct: 25, speed: 30 },
          { t: 1060, done: 45, pct: 45, speed: 36 },
        ],
        logs: ['Starting task', '[进度] 45% (45/100)'],
      },
      global: { plugins: [i18n] },
    })

    const text = wrapper.text()
    expect(text).toContain('45.0%')
    expect(text).toContain('55 left')
    expect(text).toContain('JA Ruby')
    expect(text).toContain('AZW3')
    expect(text).toContain('[ja-zh][ruby-s] norwegian.epub')
    expect(text).toContain('[进度] 45% (45/100)')
    expect(wrapper.find('svg').exists()).toBe(true)
    expect(wrapper.findAll('svg path').length).toBeGreaterThanOrEqual(2)
  })
})
