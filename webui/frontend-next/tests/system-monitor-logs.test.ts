import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '../src/i18n/en'
import SystemMonitorView from '../src/views/SystemMonitorView.vue'
import type { DocTaskStatus, LogLinesResult, SystemMetrics, TaskStatus } from '../src/api'

const apiStub = vi.hoisted(() => ({
  systemMetrics: vi.fn(),
  taskStatus: vi.fn(),
  docStatus: vi.fn(),
  config: vi.fn(),
  serverLogs: vi.fn(),
  taskLogs: vi.fn(),
  localModelLogs: vi.fn(),
}))

vi.mock('../src/api', () => ({
  ApiError: class MockApiError extends Error {},
  api: apiStub,
}))

const metrics: SystemMetrics = {
  sampled_at: 1,
  server_uptime_seconds: 1,
  cpu_percent: 1,
  memory: null,
  disk: null,
  gpu: { available: false, reason: '', devices: [] },
  metrics_error: '',
}

const taskStatus: TaskStatus = {
  state: 'idle', pid: null, book: null, resume_used: false, started_at: null, finished_at: null,
  done: 0, total: null, pct: null, rate: null, speed: null, eta: null, exit_code: null,
  started_by_scheduler: false, run_id: null, error_summary: null, cause: null, log_path: null,
}

const docTask: DocTaskStatus = {
  state: null, doc_id: null, title: null, stage: null, stage_index: null, stage_total: 0,
  done: null, total: null, pct: null, eta: null, msg: null, rate: null, speed: null,
}

function mountView() {
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
  return mount(SystemMonitorView, { global: { plugins: [i18n] } })
}

function stubClipboard(writeText: ReturnType<typeof vi.fn>): void {
  Object.defineProperty(window.navigator, 'clipboard', { value: { writeText }, configurable: true })
}

function buttonByText(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll('button').find((candidate) => candidate.text() === text)
}

function buttonDisabled(wrapper: ReturnType<typeof mount>, text: string): boolean {
  const button = buttonByText(wrapper, text)!
  return (button.element as HTMLButtonElement).disabled
}

function stubUrlCapture(): { blobs: Blob[], downloads: string[], restore: () => void } {
  const blobs: Blob[] = []
  const downloads: string[] = []
  vi.stubGlobal('URL', {
    createObjectURL: vi.fn((blob: Blob) => { blobs.push(blob); return `blob:monitor-${blobs.length}` }),
    revokeObjectURL: vi.fn(),
  })
  const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function capture(this: HTMLAnchorElement) {
    downloads.push(this.download)
  })
  return {
    blobs,
    downloads,
    restore: () => clickSpy.mockRestore(),
  }
}

// 不用 fake timers（避免与 flushPromises 的微任务互相干扰），手动登记计时器：
// fireAll 只触发未被 clearTimeout 取消的计时器，模拟真实到期行为。
function stubTimers() {
  const timers = new Map<number, () => void>()
  const cancelled = new Set<number>()
  let nextId = 0
  vi.spyOn(window, 'setTimeout').mockImplementation(((callback: () => void) => {
    nextId += 1
    timers.set(nextId, callback)
    return nextId
  }) as unknown as typeof window.setTimeout)
  vi.spyOn(window, 'clearTimeout').mockImplementation(((id: number) => {
    cancelled.add(id)
    timers.delete(id)
  }) as unknown as typeof window.clearTimeout)
  return {
    cancelled,
    pendingCount: () => timers.size,
    fireAll: () => {
      // 真实计时器到期即自行移除，不会重复触发
      for (const [id, callback] of [...timers]) {
        timers.delete(id)
        callback()
      }
    },
  }
}

function deferred<T>(): { promise: Promise<T>, resolve: (value: T) => void } {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => { resolve = res })
  return { promise, resolve }
}

describe('SystemMonitorView log copy and download', () => {
  let wrapper: ReturnType<typeof mount> | undefined

  beforeEach(() => {
    apiStub.systemMetrics.mockResolvedValue(metrics)
    apiStub.taskStatus.mockResolvedValue(taskStatus)
    apiStub.docStatus.mockResolvedValue(docTask)
    apiStub.config.mockResolvedValue({ local: null })
    apiStub.serverLogs.mockResolvedValue({ lines: [], exists: true } satisfies LogLinesResult)
    apiStub.taskLogs.mockResolvedValue({ lines: [], exists: true } satisfies LogLinesResult)
    apiStub.localModelLogs.mockResolvedValue({ lines: [], exists: true } satisfies LogLinesResult)
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = undefined
    Reflect.deleteProperty(window.navigator, 'clipboard')
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('copies only the filtered log lines to the clipboard', async () => {
    apiStub.serverLogs.mockResolvedValue({
      lines: ['INFO disk scan ok', 'ERROR boom crashed', 'INFO disk full'],
      exists: true,
    } satisfies LogLinesResult)
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard(writeText)
    wrapper = mountView()
    await flushPromises()

    await wrapper.find('input').setValue('disk')
    const copyButton = buttonByText(wrapper, 'Copy')
    expect(copyButton).toBeDefined()
    await copyButton!.trigger('click')
    await flushPromises()

    expect(writeText).toHaveBeenCalledOnce()
    expect(writeText).toHaveBeenCalledWith('INFO disk scan ok\nINFO disk full')
    expect(copyButton!.text()).toBe('Copied')
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it('reports a copy failure separately from log load errors', async () => {
    apiStub.serverLogs.mockResolvedValue({ lines: ['line one'], exists: true } satisfies LogLinesResult)
    const writeText = vi.fn().mockRejectedValue(new Error('clipboard denied'))
    stubClipboard(writeText)
    wrapper = mountView()
    await flushPromises()

    const copyButton = buttonByText(wrapper, 'Copy')!
    await copyButton.trigger('click')
    await flushPromises()

    const alerts = wrapper.findAll('[role="alert"]')
    expect(alerts).toHaveLength(1)
    expect(alerts[0].text()).toBe(en.monitor.copyFailed)
    expect(wrapper.text()).toContain('line one')
    expect(copyButton.text()).toBe('Copy')
  })

  it('shows log unavailability without raising a copy error', async () => {
    apiStub.serverLogs.mockResolvedValue({ lines: [], exists: false } satisfies LogLinesResult)
    wrapper = mountView()
    await flushPromises()

    const alerts = wrapper.findAll('[role="alert"]')
    expect(alerts).toHaveLength(1)
    expect(alerts[0].text()).toBe(en.monitor.logsUnavailable)
    expect(buttonDisabled(wrapper, 'Copy')).toBe(true)
    expect(buttonDisabled(wrapper, 'Download')).toBe(true)
  })

  it('downloads filtered logs under source-specific filenames for all three sources', async () => {
    apiStub.serverLogs.mockResolvedValue({
      lines: ['INFO disk ok', 'ERROR unrelated'],
      exists: true,
    } satisfies LogLinesResult)
    apiStub.taskLogs.mockResolvedValue({ lines: ['task disk line'], exists: true } satisfies LogLinesResult)
    apiStub.localModelLogs.mockResolvedValue({ lines: ['model disk line'], exists: true } satisfies LogLinesResult)
    const captured = stubUrlCapture()

    wrapper = mountView()
    await flushPromises()
    await wrapper.find('input').setValue('disk')

    const downloadButton = buttonByText(wrapper, 'Download')!
    await downloadButton.trigger('click')
    expect(captured.downloads).toEqual(['mollibrary-server-logs.txt'])
    expect(await captured.blobs[0].text()).toBe('INFO disk ok')

    await wrapper.find('select').setValue('translation')
    await flushPromises()
    await downloadButton.trigger('click')
    expect(captured.downloads).toEqual(['mollibrary-server-logs.txt', 'mollibrary-translation-logs.txt'])
    expect(await captured.blobs[1].text()).toBe('task disk line')

    await wrapper.find('select').setValue('model')
    await flushPromises()
    await downloadButton.trigger('click')
    expect(captured.downloads).toEqual([
      'mollibrary-server-logs.txt', 'mollibrary-translation-logs.txt', 'mollibrary-model-logs.txt',
    ])
    expect(await captured.blobs[2].text()).toBe('model disk line')

    captured.restore()
  })

  it('ignores a stale server response that arrives after the source changed', async () => {
    const stale = deferred<LogLinesResult>()
    apiStub.serverLogs.mockReturnValue(stale.promise)
    apiStub.taskLogs.mockResolvedValue({ lines: ['task disk line'], exists: true } satisfies LogLinesResult)
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard(writeText)
    const captured = stubUrlCapture()

    wrapper = mountView()
    await flushPromises()
    // 初始 server 请求仍在途：按钮禁用，旧内容不残留
    expect(buttonDisabled(wrapper, 'Copy')).toBe(true)
    expect(buttonDisabled(wrapper, 'Download')).toBe(true)
    expect(wrapper.text()).toContain(en.monitor.noLogs)

    await wrapper.find('select').setValue('translation')
    await flushPromises()
    expect(wrapper.text()).toContain('task disk line')

    // 迟到的旧源响应不得覆盖当前日志，也不得让复制/下载拿到旧内容套新文件名
    stale.resolve({ lines: ['STALE SERVER LINE'], exists: true } satisfies LogLinesResult)
    await flushPromises()
    expect(wrapper.text()).toContain('task disk line')
    expect(wrapper.text()).not.toContain('STALE SERVER LINE')

    await buttonByText(wrapper, 'Copy')!.trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledOnce()
    expect(writeText).toHaveBeenCalledWith('task disk line')

    await buttonByText(wrapper, 'Download')!.trigger('click')
    expect(captured.downloads).toEqual(['mollibrary-translation-logs.txt'])
    expect(await captured.blobs[0].text()).toBe('task disk line')

    captured.restore()
  })

  it('disables copy and download while logs are loading', async () => {
    apiStub.serverLogs.mockReturnValue(new Promise<LogLinesResult>(() => {}))
    wrapper = mountView()
    await flushPromises()

    expect(buttonDisabled(wrapper, 'Copy')).toBe(true)
    expect(buttonDisabled(wrapper, 'Download')).toBe(true)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it('disables copy and download while the filtered result is empty', async () => {
    apiStub.serverLogs.mockResolvedValue({ lines: ['INFO disk ok'], exists: true } satisfies LogLinesResult)
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard(writeText)
    wrapper = mountView()
    await flushPromises()
    expect(buttonDisabled(wrapper, 'Copy')).toBe(false)

    await wrapper.find('input').setValue('no-match')
    expect(wrapper.text()).toContain(en.monitor.noLogs)
    expect(buttonDisabled(wrapper, 'Copy')).toBe(true)
    expect(buttonDisabled(wrapper, 'Download')).toBe(true)

    await buttonByText(wrapper, 'Copy')!.trigger('click')
    await flushPromises()
    expect(writeText).not.toHaveBeenCalled()

    await wrapper.find('input').setValue('')
    expect(buttonDisabled(wrapper, 'Copy')).toBe(false)
    await buttonByText(wrapper, 'Copy')!.trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith('INFO disk ok')
  })

  it('prevents an older copied-state timer from undoing a newer copied state', async () => {
    const timers = stubTimers()
    apiStub.serverLogs.mockResolvedValue({ lines: ['line one', 'line two'], exists: true } satisfies LogLinesResult)
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard(writeText)
    wrapper = mountView()
    await flushPromises()

    const copyButton = buttonByText(wrapper, 'Copy')!
    await copyButton.trigger('click')
    await flushPromises()
    expect(copyButton.text()).toBe('Copied')
    expect(timers.pendingCount()).toBe(1)

    await copyButton.trigger('click')
    await flushPromises()
    expect(copyButton.text()).toBe('Copied')
    // 第二次复制时旧计时器必须已被取消，才不会在中途把状态复位
    expect(timers.cancelled.has(1)).toBe(true)
    expect(timers.pendingCount()).toBe(1)

    timers.fireAll()
    await flushPromises()
    expect(copyButton.text()).toBe('Copy')
    expect(timers.pendingCount()).toBe(0)
  })

  it('cancels the copied-state timer on unmount', async () => {
    const timers = stubTimers()
    apiStub.serverLogs.mockResolvedValue({ lines: ['line one'], exists: true } satisfies LogLinesResult)
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard(writeText)
    wrapper = mountView()
    await flushPromises()

    const copyButton = buttonByText(wrapper, 'Copy')!
    await copyButton.trigger('click')
    await flushPromises()
    expect(copyButton.text()).toBe('Copied')
    expect(timers.pendingCount()).toBe(1)

    wrapper.unmount()
    wrapper = undefined
    expect(timers.pendingCount()).toBe(0)
  })
})
