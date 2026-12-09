// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ScheduleQueueView from '../src/views/ScheduleQueueView.vue'
import { i18n } from '../src/i18n'
import type { ScheduleStatus } from '../src/api'

const { mockApi } = vi.hoisted(() => ({
  mockApi: {
    schedule: vi.fn(),
    saveSchedule: vi.fn(),
    listBooks: vi.fn(async () => []),
    languages: vi.fn(async () => []),
    config: vi.fn(async () => ({
      model_source: 'cloud', api_key: '', api_key_set: false, api_style: 'auto',
      language: 'zh-hans', source_language: 'auto', temperature: 1,
      translation_profile: 'standard', max_segment_chars: 320, single_sentence: false,
      single_translate: false, translation_first: false, glossary: false,
      use_context: true, translate_tags: 'p', translation_style: '', prompt: '', proxy: '',
    })),
    taskStatus: vi.fn(async () => { throw new Error('unused in test') }),
    taskLogs: vi.fn(async () => ({ lines: [] })),
  },
}))

vi.mock('../src/api', () => ({
  api: mockApi,
  ApiError: class ApiError extends Error {},
  UnavailableError: class UnavailableError extends Error {},
  coverUrl: (name: string) => `/api/books/cover?name=${encodeURIComponent(name)}`,
  createTaskStream: () => ({ close: () => {} }),
  createDocumentStream: () => ({ close: () => {} }),
}))

function makeStatus(overrides: Partial<ScheduleStatus> = {}): ScheduleStatus {
  return {
    enabled: false, start: '23:00', end: '07:00',
    weekdays: [1, 3, 5],
    windows: [{ start: '23:00', end: '07:00' }],
    auto_resume: true, manual_stop: false, has_task: false, completed: false,
    task_book: null, task_model_source: 'cloud', task_source_language: 'auto',
    task_language: 'zh-hans', in_window: false,
    next_action: 'start', next_at: '2026-12-07T23:00:00', countdown: 3600,
    timezone: { name: 'Asia/Shanghai', offset: 'UTC+08:00', label: 'CST' },
    queue_index: 0, queue_length: 0, queue: [], events: [],
    ...overrides,
  }
}

async function makeWrapper(): Promise<VueWrapper> {
  const wrapper = mount(ScheduleQueueView, {
    global: { plugins: [i18n, createPinia()] },
  })
  await flushPromises()
  return wrapper
}

function windowGroups(wrapper: VueWrapper) {
  return wrapper.findAll('[role="group"][aria-label^="Window"]')
}

function windowSaveButton(wrapper: VueWrapper) {
  return wrapper.findAll('button').find((button) => button.text().includes('Save time window'))!
}

describe('ScheduleQueueView weekday/window editor', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    i18n.global.locale.value = 'en'
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.clearAllMocks()
  })

  it('loads windows, weekdays, and the server timezone into the form', async () => {
    mockApi.schedule.mockResolvedValue(makeStatus({
      windows: [{ start: '23:00', end: '07:00' }, { start: '12:00', end: '13:00' }],
      weekdays: [1, 3, 5],
    }))
    const wrapper = await makeWrapper()

    const groups = windowGroups(wrapper)
    expect(groups).toHaveLength(2)
    expect(groups[0]!.find('input[type="time"]').element as HTMLInputElement).toBeTruthy()
    const starts = wrapper.findAll('input[type="time"]').map((input) => (input.element as HTMLInputElement).value)
    expect(starts).toEqual(['23:00', '07:00', '12:00', '13:00'])
    expect((wrapper.find('input[aria-label="Mon"]').element as HTMLInputElement).checked).toBe(true)
    expect((wrapper.find('input[aria-label="Tue"]').element as HTMLInputElement).checked).toBe(false)
    expect((wrapper.find('input[aria-label="Fri"]').element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.text()).toContain('CST')

    wrapper.unmount()
  })

  it('adds and removes window rows but keeps at least one', async () => {
    mockApi.schedule.mockResolvedValue(makeStatus())
    const wrapper = await makeWrapper()

    expect(windowGroups(wrapper)).toHaveLength(1)
    const removeButtons = () => wrapper.findAll('button[aria-label="Remove window"]')
    expect(removeButtons()[0]!.attributes('disabled')).toBeDefined()

    await wrapper.findAll('button').find((button) => button.text().includes('Add window'))!.trigger('click')
    expect(windowGroups(wrapper)).toHaveLength(2)
    expect(removeButtons()[0]!.attributes('disabled')).toBeUndefined()

    await removeButtons()[1]!.trigger('click')
    expect(windowGroups(wrapper)).toHaveLength(1)
    expect(removeButtons()[0]!.attributes('disabled')).toBeDefined()

    wrapper.unmount()
  })

  it('toggles weekdays and saves the new fields to the server', async () => {
    mockApi.schedule.mockResolvedValue(makeStatus())
    mockApi.saveSchedule.mockResolvedValue(makeStatus({ weekdays: [1, 2, 3, 5] }))
    const wrapper = await makeWrapper()

    await wrapper.find('input[aria-label="Tue"]').setValue(true)
    await windowSaveButton(wrapper).trigger('click')
    await flushPromises()

    expect(mockApi.saveSchedule).toHaveBeenCalledTimes(1)
    expect(mockApi.saveSchedule).toHaveBeenCalledWith({
      enabled: false,
      weekdays: [1, 2, 3, 5],
      windows: [{ start: '23:00', end: '07:00' }],
      auto_resume: true,
    })
    expect(wrapper.text()).toContain('Schedule settings saved.')

    wrapper.unmount()
  })

  it('blocks an empty weekday set client-side', async () => {
    mockApi.schedule.mockResolvedValue(makeStatus())
    const wrapper = await makeWrapper()

    await wrapper.find('input[aria-label="Mon"]').setValue(false)
    await wrapper.find('input[aria-label="Wed"]').setValue(false)
    await wrapper.find('input[aria-label="Fri"]').setValue(false)

    expect(windowSaveButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('Select at least one run day.')
    expect(mockApi.saveSchedule).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('blocks overlapping windows client-side', async () => {
    mockApi.schedule.mockResolvedValue(makeStatus({
      windows: [{ start: '08:00', end: '10:00' }, { start: '09:30', end: '11:00' }],
      weekdays: [1],
    }))
    const wrapper = await makeWrapper()

    expect(windowSaveButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('Run windows must not overlap')
    expect(mockApi.saveSchedule).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('shows the manual stop notice only when the server reports manual_stop', async () => {
    mockApi.schedule.mockResolvedValue(makeStatus({ manual_stop: true }))
    const stopped = await makeWrapper()

    expect(stopped.text()).toContain('stopped manually')
    expect(stopped.text()).toContain('replacing the queue resumes it')

    stopped.unmount()

    mockApi.schedule.mockResolvedValue(makeStatus({ manual_stop: false }))
    const running = await makeWrapper()

    expect(running.text()).not.toContain('stopped manually')

    running.unmount()
  })

  it('shows per-window duration and the overnight hint', async () => {
    mockApi.schedule.mockResolvedValue(makeStatus({
      windows: [{ start: '08:00', end: '10:00' }, { start: '22:00', end: '02:00' }],
      weekdays: [1],
    }))
    const wrapper = await makeWrapper()

    const groups = windowGroups(wrapper)
    expect(groups[0]!.text()).toContain('2h')
    expect(groups[0]!.text()).not.toContain('Overnight window')
    expect(groups[1]!.text()).toContain('4h')
    expect(groups[1]!.text()).toContain('Overnight window')

    wrapper.unmount()
  })
})
