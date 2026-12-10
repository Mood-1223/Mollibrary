// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import BookMergeView from '../src/views/BookMergeView.vue'
import { i18n } from '../src/i18n'
import { AUTO_JOB_STORAGE_KEY } from '../src/lib/auto-job-record'

const { apiMock, autoMergeApi, bookMergeApi, ApiError, UnavailableError, capture } = vi.hoisted(() => {
  class ApiError extends Error {
    constructor(public status: number, message: string) {
      super(message)
      this.name = 'ApiError'
    }
  }
  class UnavailableError extends Error {
    constructor(message = 'network unavailable') {
      super(message)
      this.name = 'UnavailableError'
    }
  }
  const capture = {
    startPayloads: [] as Record<string, unknown>[],
    storageAtStart: [] as (string | null)[],
    statusIds: [] as string[],
  }
  const bookRow = (name: string, mtime: number) => ({
    name, type: 'epub', size: 1024, mtime, has_bilingual: false, has_temp: false,
    has_preview: false, bin_done: null, bin_corrupted: false, bin_error: null, terms_count: 0,
  })
  const apiMock = {
    listBooks: vi.fn(async () => [bookRow('orig.epub', 1), bookRow('trans.epub', 2)]),
    outputs: vi.fn(async () => []),
    uploadBook: vi.fn(async () => { throw new Error('unused in test') }),
    cloudProfiles: vi.fn(async () => ({ profiles: [] })),
    languages: vi.fn(async () => []),
  }
  const runningJob = (jobId: string) => ({ job_id: jobId, status: 'running', stage: 'queued', done: 0, total: 3 })
  const autoMergeApi = {
    capabilities: vi.fn(async () => ({ embeddings: { e5: true, labse: false }, local_model: 'local-mt' })),
    start: vi.fn(async (payload: Record<string, unknown>) => {
      capture.startPayloads.push(payload)
      capture.storageAtStart.push(localStorage.getItem(AUTO_JOB_STORAGE_KEY))
      return runningJob(payload.job_id as string)
    }),
    status: vi.fn(async (jobId: string) => {
      capture.statusIds.push(jobId)
      return { job_id: jobId, status: 'running', stage: 'translating', done: 1, total: 3 }
    }),
    resume: vi.fn(async (jobId: string) => runningJob(jobId)),
  }
  const bookMergeApi = {
    chapters: vi.fn(async (_name: string, translated: boolean) => ({
      revision: translated ? 'r-trans' : 'r-orig',
      chapters: [{ id: translated ? 't1' : 'o1', title: 'Chapter One', count: 4 }],
    })),
    preview: vi.fn(async () => { throw new Error('unused in test') }),
    export: vi.fn(async () => { throw new Error('unused in test') }),
  }
  return { apiMock, autoMergeApi, bookMergeApi, ApiError, UnavailableError, capture }
})

vi.mock('../src/api', () => ({
  api: apiMock,
  ApiError,
  UnavailableError,
  coverUrl: (name: string) => `/api/books/cover?name=${encodeURIComponent(name)}`,
  downloadUrl: (path: string, params: Record<string, string>) =>
    `${path}?${new URLSearchParams(params).toString()}`,
  createTaskStream: () => ({ close: () => {} }),
  createDocumentStream: () => ({ close: () => {} }),
}))

vi.mock('../src/api/book-merge', () => ({
  autoMergeApi,
  bookMergeApi,
  referenceMergeApi: {
    chapters: vi.fn(async () => ({ matches: [], seconds: 0 })),
    plan: vi.fn(async () => { throw new Error('unused in test') }),
    start: vi.fn(async () => { throw new Error('unused in test') }),
    status: vi.fn(async () => { throw new Error('unused in test') }),
  },
}))

function completedJob(reportOverride: Record<string, unknown>) {
  return {
    job_id: 'a'.repeat(32),
    status: 'completed',
    stage: 'completed',
    done: 3,
    total: 3,
    result: {
      path: 'outputs/book_bilingual.epub',
      report: {
        source_blocks: 10, reused_blocks: 8, translated_blocks: 2, original_only_blocks: 0,
        verified_blocks: 6, repaired_blocks: 1, issues: {}, seconds: 12, manual_interventions: 0,
        ...reportOverride,
      },
    },
  }
}

async function makeWrapper(): Promise<VueWrapper> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/book-merge', component: BookMergeView },
      { path: '/:pathMatch(.*)*', component: { template: '<div />' } },
    ],
  })
  await router.push('/book-merge')
  await router.isReady()
  const wrapper = mount({ template: '<router-view />' }, {
    global: { plugins: [i18n, createPinia(), router] },
  })
  await flushPromises()
  return wrapper
}

/** 选好两本书并等章节载入，使 inputs 可用、自动合并卡片可见。 */
async function selectBooks(wrapper: VueWrapper): Promise<void> {
  const selects = wrapper.findAll('select')
  await selects[0]!.setValue('orig.epub')
  await selects[1]!.setValue('trans.epub')
  await flushPromises()
}

function button(wrapper: VueWrapper, label: string) {
  const found = wrapper.findAll('button').find((b) => b.text().includes(label))
  expect(found, `button ${label} should exist`).toBeTruthy()
  return found!
}

beforeEach(() => {
  setActivePinia(createPinia())
  i18n.global.locale.value = 'zh-CN'
  localStorage.clear()
  capture.startPayloads.length = 0
  capture.storageAtStart.length = 0
  capture.statusIds.length = 0
})

afterEach(() => {
  vi.clearAllMocks()
  vi.useRealTimers()
})

describe('auto merge job id lifecycle', () => {
  it('pre-generates a 32-hex job id, persists it before the request and sends it in the payload', async () => {
    const wrapper = await makeWrapper()
    await selectBooks(wrapper)
    await button(wrapper, '开始自动合并').trigger('click')
    await flushPromises()

    expect(autoMergeApi.start).toHaveBeenCalledTimes(1)
    const payload = capture.startPayloads[0]!
    expect(String(payload.job_id)).toMatch(/^[0-9a-f]{32}$/)

    const saved = JSON.parse(capture.storageAtStart[0]!) as { job_id: string; submitted_at: number }
    expect(saved.job_id).toBe(payload.job_id)
    expect(typeof saved.submitted_at).toBe('number')

    expect(capture.statusIds[0]).toBe(payload.job_id)
    const onDisk = JSON.parse(localStorage.getItem(AUTO_JOB_STORAGE_KEY)!) as { job_id: string }
    expect(onDisk.job_id).toBe(payload.job_id)
    expect(wrapper.text()).toContain('章节进度 1 / 3')
    wrapper.unmount()
  })

  it('keeps polling the same id when the start request is lost and allows stopping the tracking only', async () => {
    autoMergeApi.start.mockImplementationOnce(async () => { throw new UnavailableError() })
    // 首次状态查询挂起，观察“未确认”占位状态
    autoMergeApi.status.mockImplementationOnce(async (jobId: string) => {
      capture.statusIds.push(jobId)
      return new Promise(() => {})
    })
    const wrapper = await makeWrapper()
    await selectBooks(wrapper)
    await button(wrapper, '开始自动合并').trigger('click')
    await flushPromises()

    // 响应丢失：记录保留、界面进入“未确认”状态并继续查询同一 ID
    const savedId = (JSON.parse(localStorage.getItem(AUTO_JOB_STORAGE_KEY)!) as { job_id: string }).job_id
    expect(savedId).toMatch(/^[0-9a-f]{32}$/)
    expect(wrapper.text()).toContain('启动请求未收到确认')
    expect(capture.statusIds[0]).toBe(savedId)
    expect(wrapper.text()).toContain('章节进度 0 / 0')

    // 取消跟踪只清 UI 记录，不调用 resume/取消接口
    await button(wrapper, '取消跟踪').trigger('click')
    await flushPromises()
    expect(localStorage.getItem(AUTO_JOB_STORAGE_KEY)).toBeNull()
    expect(autoMergeApi.resume).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('章节进度')
    wrapper.unmount()
  })

  it('restores a legacy plain-string record and resumes polling that id after reload', async () => {
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, 'f81d4fae7dec11d0a76500a0c91e6bf6')
    const wrapper = await makeWrapper()
    await flushPromises()

    expect(capture.statusIds[0]).toBe('f81d4fae7dec11d0a76500a0c91e6bf6')
    expect(wrapper.text()).toContain('章节进度 1 / 3')
    wrapper.unmount()
  })

  it('keeps polling through transient 404s within the grace window', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_000_000)
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, JSON.stringify({ job_id: 'a'.repeat(32), submitted_at: 1_000_000 }))
    autoMergeApi.status.mockImplementationOnce(async () => { throw new ApiError(404, 'not found yet') })
    const wrapper = await makeWrapper()
    await flushPromises()

    expect(wrapper.text()).toContain('暂时失去任务连接')
    expect(localStorage.getItem(AUTO_JOB_STORAGE_KEY)).toBeTruthy()
    expect(wrapper.text()).toContain('排队等待')

    await vi.advanceTimersByTimeAsync(2_100)
    expect(wrapper.text()).toContain('章节进度 1 / 3')
    expect(wrapper.text()).not.toContain('暂时失去任务连接')
    wrapper.unmount()
  })

  it('stops with a not-found alert once the grace window expires and offers retry/clear', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_000_000)
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, JSON.stringify({ job_id: 'a'.repeat(32), submitted_at: 1_000_000 - 61_000 }))
    autoMergeApi.status.mockImplementationOnce(async () => { throw new ApiError(404, 'not found') })
    const wrapper = await makeWrapper()
    await flushPromises()

    expect(wrapper.text()).toContain('没有找到这个任务')
    expect(localStorage.getItem(AUTO_JOB_STORAGE_KEY)).toBeTruthy()

    await button(wrapper, '重试').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('章节进度 1 / 3')
    wrapper.unmount()
  })

  it('stops silently-polling after repeated 5xx and offers retry/clear', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_000_000)
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, JSON.stringify({ job_id: 'a'.repeat(32), submitted_at: 1_000_000 }))
    autoMergeApi.status.mockImplementation(async () => { throw new ApiError(500, 'HTTP 500') })
    const wrapper = await makeWrapper()
    await flushPromises()
    expect(wrapper.text()).not.toContain('多次尝试后仍无法查询任务状态')

    await vi.advanceTimersByTimeAsync(12_500)
    expect(wrapper.text()).toContain('多次尝试后仍无法查询任务状态')
    expect(wrapper.text()).toContain('HTTP 500')
    expect(localStorage.getItem(AUTO_JOB_STORAGE_KEY)).toBeTruthy()

    // 重试会重新查同一任务号（此处仍 5xx，回到轮询中提示）
    await button(wrapper, '重试').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('暂时失去任务连接')

    // 再次持续失败后回到停滞入口；清除记录后不再继续轮询
    await vi.advanceTimersByTimeAsync(12_500)
    expect(wrapper.text()).toContain('多次尝试后仍无法查询任务状态')
    await button(wrapper, '清除记录').trigger('click')
    await flushPromises()
    expect(localStorage.getItem(AUTO_JOB_STORAGE_KEY)).toBeNull()
    expect(wrapper.text()).not.toContain('多次尝试后仍无法查询任务状态')
    wrapper.unmount()
  })

  it('clears the record on a definitive 4xx status failure so a retry is easy', async () => {
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, JSON.stringify({ job_id: 'a'.repeat(32), submitted_at: Date.now() }))
    autoMergeApi.status.mockImplementationOnce(async () => { throw new ApiError(422, 'bad request') })
    const wrapper = await makeWrapper()
    await flushPromises()

    expect(localStorage.getItem(AUTO_JOB_STORAGE_KEY)).toBeNull()
    expect(wrapper.text()).toContain('bad request')
    expect(wrapper.text()).not.toContain('章节进度')
    wrapper.unmount()
  })
})

describe('auto merge result warnings', () => {
  async function mountWithReport(report: Record<string, unknown>): Promise<VueWrapper> {
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, JSON.stringify({ job_id: 'a'.repeat(32), submitted_at: Date.now() }))
    autoMergeApi.status.mockImplementationOnce(async () => completedJob(report))
    return makeWrapper()
  }

  it('warns instead of showing plain success when neither reuse nor translation happened', async () => {
    const wrapper = await mountWithReport({ reused_blocks: 0, translated_blocks: 0, original_only_blocks: 10 })
    const text = wrapper.text()
    expect(text).toContain('未生成双语内容')
    expect(text).not.toContain('合并完成，耗时')

    const links = wrapper.findAll('a')
    const download = links.find((a) => a.text().includes('下载 EPUB（仅原文）'))
    expect(download?.attributes('href')).toBe('/api/download?name=book_bilingual.epub')
    expect(links.some((a) => a.text().includes('排版工作台'))).toBe(false)
    expect(links.some((a) => a.text().includes('下载质量报告'))).toBe(true)
    wrapper.unmount()
  })

  it('prominently flags zero reuse while translations were generated', async () => {
    const wrapper = await mountWithReport({ reused_blocks: 0, translated_blocks: 6 })
    const text = wrapper.text()
    expect(text).toContain('未复用出版译文')
    expect(text).toContain('合并完成，耗时')
    expect(wrapper.findAll('a').some((a) => a.text().includes('排版工作台'))).toBe(true)
    wrapper.unmount()
  })

  it('keeps the plain success copy when blocks were reused', async () => {
    const wrapper = await mountWithReport({ reused_blocks: 8, translated_blocks: 2 })
    const text = wrapper.text()
    expect(text).toContain('合并完成，耗时 12 秒')
    expect(text).not.toContain('未复用出版译文')
    expect(text).not.toContain('未生成双语内容')
    expect(wrapper.findAll('a').some((a) => a.text().includes('排版工作台'))).toBe(true)
    wrapper.unmount()
  })
})
