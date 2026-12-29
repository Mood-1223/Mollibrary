// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import TranslationStudioView from '../src/views/TranslationStudioView.vue'
import { i18n } from '../src/i18n'
import { useTaskStore } from '../src/stores/task'
import type { BookRow, OutputRow } from '../src/api'

const { mockApi, outputRows } = vi.hoisted(() => {
  const outputRows: unknown[] = []
  return {
    outputRows,
    mockApi: {
      listBooks: vi.fn(async (): Promise<BookRow[]> => [
        {
          name: 'book-a.epub', type: 'epub', size: 2000, mtime: 1, has_bilingual: true,
          has_temp: false, has_preview: false, bin_done: null, bin_corrupted: false,
          bin_error: null, terms_count: 0,
        },
        {
          name: 'book-b.epub', type: 'epub', size: 3000, mtime: 2, has_bilingual: true,
          has_temp: false, has_preview: false, bin_done: null, bin_corrupted: false,
          bin_error: null, terms_count: 0,
        },
      ]),
      languages: vi.fn(async () => [
        { code: 'zh-hans', name: 'Chinese (Simplified)' },
        { code: 'ja', name: 'Japanese' },
        { code: 'en', name: 'English' },
      ]),
      config: vi.fn(async () => ({
        model_source: 'cloud', api_key: '', api_key_set: false, api_style: 'auto',
        language: 'zh-hans', source_language: 'auto', temperature: 1,
        translation_profile: 'standard', single_sentence: false,
        single_translate: false, translation_first: false, glossary: false,
        use_context: true, translate_tags: 'p', translation_style: '', prompt: '', proxy: '',
        output_naming_style: 'en',
        cloud_peak_avoidance: false, cloud_peak_start: '09:00', cloud_peak_end: '23:00',
      })),
      saveConfig: vi.fn(async (patch: Record<string, unknown>) => ({
        model_source: 'cloud', api_key: '', api_key_set: false, api_style: 'auto',
        language: 'zh-hans', source_language: 'auto', temperature: 1,
        translation_profile: 'standard', single_sentence: false,
        single_translate: false, translation_first: false, glossary: false,
        use_context: true, translate_tags: 'p', translation_style: '', prompt: '', proxy: '',
        output_naming_style: 'en',
        cloud_peak_avoidance: false, cloud_peak_start: '09:00', cloud_peak_end: '23:00',
        ...patch,
      })),
      schedule: vi.fn(async () => ({
        enabled: false, start: '23:00', end: '09:00', weekdays: [1, 2, 3, 4, 5, 6, 7],
        windows: [{ start: '23:00', end: '09:00' }], auto_resume: true, manual_stop: false,
        has_task: false, completed: false, task_book: null, task_model_source: 'cloud',
        task_source_language: 'auto', task_language: null, in_window: false,
        next_action: 'start', next_at: '', countdown: 0,
        timezone: { name: 'UTC', offset: '+00:00', label: 'UTC' },
        queue_index: 0, queue_length: 0, queue: [], events: [],
      })),
      saveSchedule: vi.fn(async () => ({ ok: true })),
      bookMeta: vi.fn(async () => ({
        title: 'Book A', author: '', language: 'en', toc: [],
        chapters: [{ file_name: 'chapter.xhtml', title: 'Chapter One', paragraphs: 3 }],
        paragraphs: 3,
      })),
      localModelHealth: vi.fn(async () => ({
        available: true, healthy: true, probe: 'ok', models: ['hymt2-local'], hint: '',
        model_name: 'hymt2-local', model_key: 'hymt2-1.8b', model_label: 'Hy-MT2 1.8B',
      })),
      localModelCatalog: vi.fn(async () => ({
        default: 'hymt2-1.8b',
        current: 'hymt2-1.8b',
        current_mode: 'gpu:0',
        models: [
          { key: 'hymt2-1.8b', label: 'Hy-MT2 1.8B', file: 'Hy-MT2-1.8B-Q4_K_M.gguf', bytes: 1, cached: true },
          { key: 'translategemma-4b', label: 'TranslateGemma 4B', file: 'translategemma-4b-it.Q4_K_M.gguf', bytes: 2, cached: true },
          { key: 'hunyuan-mt-7b', label: 'Hunyuan-MT 7B', file: 'Hunyuan-MT-7B.Q4_K_M.gguf', bytes: 3, cached: false },
        ],
      })),
      localModelSetupStatus: vi.fn(async () => ({
        state: 'idle', mode: '', error: '', started_at: null, finished_at: null,
      })),
      setupLocalModel: vi.fn(async () => ({
        state: 'succeeded', mode: 'gpu:0', model_key: 'translategemma-4b', error: '', started_at: 1, finished_at: 2,
      })),
      cloudProfiles: vi.fn(async () => ({
        schema: 'mollibrary-cloud-profiles-v1',
        active_id: 'p1',
        profiles: [
          { id: 'p1', name: 'OpenAI', api_base: 'https://api.openai.com/v1', model_name: 'gpt-4o-mini', api_key: '****', api_key_set: true, api_style: 'openai' },
          { id: 'p2', name: 'DeepSeek', api_base: 'https://api.deepseek.com/v1', model_name: 'deepseek-chat', api_key: '****', api_key_set: true, api_style: 'openai' },
        ],
      })),
      activateCloudProfile: vi.fn(async (id: string) => ({
        schema: 'mollibrary-cloud-profiles-v1',
        active_id: id,
        profiles: [
          { id: 'p1', name: 'OpenAI', api_base: 'https://api.openai.com/v1', model_name: 'gpt-4o-mini', api_key: '****', api_key_set: true, api_style: 'openai' },
          { id: 'p2', name: 'DeepSeek', api_base: 'https://api.deepseek.com/v1', model_name: 'deepseek-chat', api_key: '****', api_key_set: true, api_style: 'openai' },
        ],
      })),
      outputs: vi.fn(async () => [...outputRows]),
      exportOutput: vi.fn(async (name: string, format: string) => ({
        ok: true, name: name.replace(/\.epub$/i, `.${format}`), format, size: 2048,
      })),
      startTask: vi.fn(async () => { throw new Error('unused in test') }),
      stopTask: vi.fn(async () => { throw new Error('unused in test') }),
      taskStatus: vi.fn(async () => { throw new Error('unused in test') }),
      taskLogs: vi.fn(async () => ({ lines: [] })),
    },
  }
})

vi.mock('../src/api', () => ({
  api: mockApi,
  ApiError: class ApiError extends Error {},
  UnavailableError: class UnavailableError extends Error {},
  coverUrl: (name: string) => `/api/books/cover?name=${encodeURIComponent(name)}`,
  downloadUrl: (path: string, params: Record<string, string>) =>
    `${path}?${new URLSearchParams(params).toString()}`,
  createTaskStream: () => ({ close: () => {} }),
  createDocumentStream: () => ({ close: () => {} }),
}))

function makeRow(overrides: Partial<OutputRow> & { name: string }): OutputRow {
  return {
    size: 1024, mtime: 0, temp: false, preview: false, layout: false, locale: null,
    book: 'book-a.epub', format: 'epub', canonical: true, run_id: null,
    ...overrides,
  }
}

async function makeWrapper(): Promise<VueWrapper> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/translate', component: TranslationStudioView },
      { path: '/:pathMatch(.*)*', component: { template: '<div />' } },
    ],
  })
  await router.push('/translate')
  await router.isReady()
  const wrapper = mount(TranslationStudioView, {
    global: { plugins: [i18n, createPinia(), router] },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  i18n.global.locale.value = 'en'
  outputRows.splice(0, outputRows.length)
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('TranslationStudioView output presentation', () => {
  it('lists the selected book outputs with kind badges, download and layout links', async () => {
    outputRows.push(
      makeRow({ name: 'book-a_bilingual.epub' }),
      makeRow({ name: 'book-a_bilingual_preview.epub', canonical: false, preview: true }),
      makeRow({ name: 'book-a_bilingual_layout_x.epub', canonical: false, layout: true }),
    )
    const wrapper = await makeWrapper()

    const links = wrapper.findAll('a')
    const download = links.find((a) => a.attributes('href') === '/api/download?name=book-a_bilingual_preview.epub')
    expect(download).toBeTruthy()
    expect(download!.text()).toContain('Download')
    const layoutHrefs = links.filter((a) => a.text().includes('Open in Layout Studio'))
      .map((a) => a.attributes('href'))
    expect(layoutHrefs).toEqual([
      '/layout?source=book-a_bilingual.epub',
      '/layout?source=book-a_bilingual_preview.epub',
      '/layout?source=book-a_bilingual_layout_x.epub',
    ])
    const text = wrapper.text()
    expect(text).toContain('Canonical')
    expect(text).toContain('Trial preview')
    expect(text).toContain('Layout version')
  })

  it('hides outputs of other books and temp files, and offers non-EPUB output without a layout link', async () => {
    outputRows.push(
      makeRow({ name: 'book-b_bilingual.epub', book: 'book-b.epub' }),
      makeRow({ name: 'book-a_bilingual_temp.epub', temp: true, canonical: false }),
      makeRow({ name: 'book-a_bilingual.txt', format: 'txt' }),
    )
    const wrapper = await makeWrapper()

    const names = wrapper.findAll('.truncate').map((node) => node.text())
    expect(names).toEqual(['book-a_bilingual.txt'])
    expect(wrapper.findAll('a').find((a) => a.text().includes('Open in Layout Studio'))).toBeUndefined()
  })

  it('shows locale variant outputs with a locale badge and keeps them downloadable and layoutable', async () => {
    outputRows.push(
      makeRow({ name: 'book-a_bilingual_zh-hans.epub', canonical: false, locale: 'zh-hans' }),
      makeRow({
        name: 'book-a_bilingual_zh-hans_layout_a1b2c3d4e5f6.epub',
        canonical: false, layout: true, locale: 'zh-hans',
      }),
    )
    const wrapper = await makeWrapper()

    expect(wrapper.text()).toContain('Locale zh-hans')
    const links = wrapper.findAll('a')
    expect(links.some((a) => a.attributes('href') === '/api/download?name=book-a_bilingual_zh-hans.epub')).toBe(true)
    const layoutHrefs = links.filter((a) => a.text().includes('Open in Layout Studio'))
      .map((a) => a.attributes('href'))
    expect(layoutHrefs).toEqual([
      '/layout?source=book-a_bilingual_zh-hans.epub',
      '/layout?source=book-a_bilingual_zh-hans_layout_a1b2c3d4e5f6.epub',
    ])
  })

  it('shows Japanese study badges and triggers one-click AZW3 export from Translation Studio', async () => {
    outputRows.push(
      makeRow({
        name: 'book-a_bilingual_ja-short.epub', canonical: false, study: 'ja-short',
      }),
    )
    const wrapper = await makeWrapper()

    expect(wrapper.text()).toContain('JA Short Ruby')
    const azw3Button = wrapper.findAll('button').find((b) => b.text().trim() === 'AZW3')
    expect(azw3Button).toBeTruthy()
    await azw3Button!.trigger('click')
    await flushPromises()
    expect(mockApi.exportOutput).toHaveBeenCalledWith('book-a_bilingual_ja-short.epub', 'azw3')
    expect(wrapper.text()).toContain('book-a_bilingual_ja-short.azw3')
  })

  it('shows Japanese book options only after selecting Japanese as source language, with disabled vertical-to-horizontal placeholder, ruby short pairs, and AZW3 export', async () => {
    mockApi.listBooks.mockResolvedValueOnce([
      {
        name: 'norwegian.epub', title: 'ノルウェーの森', language: 'en', is_japanese: true,
        type: 'epub', size: 2000, mtime: 1, has_bilingual: false, has_temp: false,
        has_preview: false, bin_done: null, bin_corrupted: false, bin_error: null, terms_count: 0,
      },
    ])
    const wrapper = await makeWrapper()

    // While source_language is still 'auto', Japanese options must NOT appear yet
    expect(wrapper.text()).toContain('Auto detect (Japanese (ja))')
    expect(wrapper.text()).not.toContain('Convert vertical Japanese layout to horizontal')
    expect(wrapper.text()).not.toContain('Add Japanese ruby annotations after translation')

    // Select Japanese ('ja') as source language -> Japanese exclusive options appear
    const sourceSelect = wrapper.findAll('select').find((s) => s.text().includes('Auto detect'))
    expect(sourceSelect).toBeTruthy()
    await sourceSelect!.setValue('ja')
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('Japanese default · Short pairs (160)')
    expect(text).toContain('Convert vertical Japanese layout to horizontal')
    expect(text).toContain('Under construction')
    expect(wrapper.find('a[href="/settings#translation"]').exists()).toBe(true)

    // Complex segmentation buttons are moved to SettingsView, not in TranslationStudioView
    expect(wrapper.findAll('button').find((b) => b.text().trim() === '640')).toBeUndefined()

    const checkboxes = wrapper.findAll('input[type="checkbox"]')
    const verticalInput = checkboxes.find((input) =>
      (input.element.closest('label')?.textContent ?? '').includes('Convert vertical Japanese layout'))
    expect(verticalInput).toBeTruthy()
    expect((verticalInput!.element as HTMLInputElement).disabled).toBe(true)

    const checkedLabels = checkboxes
      .filter((input) => (input.element as HTMLInputElement).checked)
      .map((input) => input.element.closest('label')?.textContent ?? '')
    expect(checkedLabels.some((label) => label.includes('Japanese ruby'))).toBe(true)
    expect(checkedLabels.some((label) => label.includes('Short pairs'))).toBe(true)
    expect(checkedLabels.some((label) => label.includes('AZW3'))).toBe(true)

    // Switching source language away from Japanese hides the Japanese options again
    await sourceSelect!.setValue('en')
    await flushPromises()
    expect(wrapper.text()).not.toContain('Convert vertical Japanese layout to horizontal')
  })

  it('defaults English EPUBs to 160-char smart segmentation and AZW3 export, and supports cloud off-peak scheduling', async () => {
    mockApi.listBooks.mockResolvedValueOnce([
      {
        name: 'alice.epub', title: 'Alice in Wonderland', language: 'en', is_japanese: false,
        type: 'epub', size: 2000, mtime: 1, has_bilingual: false, has_temp: false,
        has_preview: false, bin_done: null, bin_corrupted: false, bin_error: null, terms_count: 0,
      },
    ])
    const wrapper = await makeWrapper()
    expect(wrapper.text()).toContain('Auto detect (English (en))')
    expect(wrapper.text()).toContain('English default · Smart 160')
    expect(wrapper.text()).toContain('Plan B [en-zh]')
    expect(wrapper.text()).not.toContain('Convert vertical Japanese layout')

    // Default AZW3 export is checked even for English EPUBs
    const azw3Input = wrapper.findAll('input[type="checkbox"]').find((input) =>
      (input.element.closest('label')?.textContent ?? '').includes('AZW3'))
    expect(azw3Input).toBeTruthy()
    expect((azw3Input!.element as HTMLInputElement).checked).toBe(true)

    // Enable cloud peak-hour avoidance and submit off-peak schedule
    const peakInput = wrapper.findAll('input[type="checkbox"]').find((input) =>
      (input.element.closest('label')?.textContent ?? '').includes('Avoid peak hours'))
    expect(peakInput).toBeTruthy()
    await peakInput!.setValue(true)
    await flushPromises()

    expect(wrapper.text()).toContain('Off-peak window: 23:00 → 09:00')
    const lateBtn = wrapper.findAll('button').find((b) => b.text().includes('08:30–00:30'))
    expect(lateBtn).toBeTruthy()
    await lateBtn!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Off-peak window: 00:30 → 08:30')

    const startOffPeakBtn = wrapper.findAll('button').find((b) => b.text().includes('Schedule off-peak run'))
    expect(startOffPeakBtn).toBeTruthy()
    await startOffPeakBtn!.trigger('click')
    await flushPromises()

    expect(mockApi.saveConfig).toHaveBeenCalledWith({
      cloud_peak_avoidance: true,
      cloud_peak_start: '08:30',
      cloud_peak_end: '00:30',
    })
    expect(mockApi.saveSchedule).toHaveBeenCalledWith(expect.objectContaining({
      enabled: true,
      auto_resume: true,
      windows: [{ start: '00:30', end: '08:30' }],
      queue: [expect.objectContaining({
        book: 'alice.epub',
        max_segment_chars: 160,
        auto_export_azw3: true,
      })],
    }))
  })

  it('shows the empty state when no outputs exist yet', async () => {
    const wrapper = await makeWrapper()

    expect(wrapper.text()).toContain('No bilingual outputs for this book yet')
    expect(mockApi.outputs).toHaveBeenCalledTimes(1)
  })

  it('refreshes outputs when the task transitions to completed', async () => {
    outputRows.push(makeRow({ name: 'book-a_bilingual.epub' }))
    const wrapper = await makeWrapper()
    expect(mockApi.outputs).toHaveBeenCalledTimes(1)

    outputRows.push(makeRow({ name: 'book-a_bilingual_preview.epub', canonical: false, preview: true }))
    const task = useTaskStore()
    task.status = {
      state: 'completed', pid: null, book: 'book-a.epub', resume_used: false,
      started_at: 1, finished_at: 2, done: 3, total: 3, pct: 100, rate: null,
      speed: null, eta: null, exit_code: 0, started_by_scheduler: false,
      run_id: 'r1', error_summary: null, cause: null, log_path: null,
    }
    await flushPromises()

    expect(mockApi.outputs).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('Trial preview')
  })

  it('does not refresh outputs when the status updates without completion', async () => {
    await makeWrapper()
    expect(mockApi.outputs).toHaveBeenCalledTimes(1)

    const task = useTaskStore()
    task.status = {
      state: 'running', pid: 1, book: 'book-a.epub', resume_used: false,
      started_at: 1, finished_at: null, done: 1, total: 3, pct: 33, rate: null,
      speed: null, eta: null, exit_code: null, started_by_scheduler: false,
      run_id: 'r1', error_summary: null, cause: null, log_path: null,
    }
    await flushPromises()

    expect(mockApi.outputs).toHaveBeenCalledTimes(1)
  })

  it('survives a failing outputs endpoint without losing the rest of the page', async () => {
    mockApi.outputs.mockRejectedValueOnce(new Error('outputs down'))
    const wrapper = await makeWrapper()

    expect(wrapper.text()).toContain('outputs down')
    expect(wrapper.text()).toContain('Translation Studio')
  })

  it('allows switching local models directly in Translation Studio', async () => {
    const wrapper = await makeWrapper()

    const localBtn = wrapper.findAll('button').find((b) => b.text().trim() === 'Local')
    expect(localBtn).toBeTruthy()
    await localBtn!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Hy-MT2 1.8B')
    const selects = wrapper.findAll('select')
    const localModelSelect = selects.find((s) => s.text().includes('TranslateGemma 4B'))
    expect(localModelSelect).toBeTruthy()

    await localModelSelect!.setValue('translategemma-4b')
    await flushPromises()

    expect(wrapper.text()).toContain('Selected local model is not loaded yet')
    const switchBtn = wrapper.findAll('button').find((b) => b.text().includes('Switch & start'))
    expect(switchBtn).toBeTruthy()
    await switchBtn!.trigger('click')
    await flushPromises()

    expect(mockApi.setupLocalModel).toHaveBeenCalledWith('gpu:0', 'translategemma-4b')
  })

  it('allows switching saved cloud profiles directly in Translation Studio', async () => {
    const wrapper = await makeWrapper()

    const cloudSelect = wrapper.findAll('select').find((s) => s.text().includes('DeepSeek'))
    expect(cloudSelect).toBeTruthy()
    await cloudSelect!.setValue('p2')
    await flushPromises()

    expect(mockApi.activateCloudProfile).toHaveBeenCalledWith('p2')
  })
})
