import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, UnavailableError, request } from '../src/api/client'
import { api } from '../src/api'
import {
  createTaskStream,
  type EventSourceLike,
  type TaskStreamHandlers,
} from '../src/api/sse'

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('API request errors', () => {
  it('keeps the server detail and status for non-success responses', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: 'Book is busy' }), {
          status: 409,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )

    const result = request('/api/books')
    await expect(result).rejects.toBeInstanceOf(ApiError)
    await expect(result).rejects.toMatchObject({
      name: 'ApiError',
      status: 409,
      message: 'Book is busy',
    })
  })

  it('reports a network failure as unavailable', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('offline')))

    await expect(request('/api/books')).rejects.toBeInstanceOf(UnavailableError)
  })
})

describe('translation task API', () => {
  it('posts the typed task payload to the existing start endpoint', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ state: 'running' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)
    const payload = {
      book: 'fixture.epub', model_source: 'cloud' as const, model_name: '', api_key: '', api_base: '',
      language: 'zh-hans', source_language: 'auto', temperature: 1,
      translation_profile: 'standard' as const, max_segment_chars: 320,
      single_sentence: false,
      single_translate: false, translation_first: false, glossary: false, glossary_refresh: false,
      use_context: false, prompt: '', translate_tags: 'p', translation_style: '',
      test: false, test_num: 10, proxy: '', only_filelist: '', resume: null,
    }

    await api.startTask(payload)

    expect(fetchMock).toHaveBeenCalledWith('/api/task/start', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify(payload),
    }))
  })
})

describe('model settings API', () => {
  it('uses the existing settings, model-list, and verification endpoints', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ ok: true, models: [] }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)

    await api.saveConfig({ model_source: 'cloud', cloud: { api_base: 'https://example.test/v1' } })
    await api.fetchModels('https://example.test/v1', '****masked', 'openai')
    await api.verifyModel({
      model_source: 'local', api_key: '', api_base: '', model_name: '', api_style: '',
      translation_profile: 'standard', language: 'zh-hans', source_language: 'auto',
    })
    await api.saveSchedule({ enabled: true, start: '23:00', end: '07:00', auto_resume: true, queue: [] })

    expect(fetchMock.mock.calls.map(([url, init]) => [url, (init as RequestInit).method])).toEqual([
      ['/api/config', 'PUT'],
      ['/api/models/fetch', 'POST'],
      ['/api/model/verify', 'POST'],
      ['/api/schedule', 'PUT'],
    ])
    expect(JSON.parse(fetchMock.mock.calls[1]![1]!.body as string)).toMatchObject({ api_key: '****masked' })
    expect(JSON.parse(fetchMock.mock.calls[2]![1]!.body as string)).toMatchObject({ model_source: 'local', api_key: '' })
  })
})

class FakeEventSource implements EventSourceLike {
  static instances: FakeEventSource[] = []
  readonly listeners = new Map<string, (event: MessageEvent) => void>()
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  closed = false

  constructor(readonly url: string) {
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, listener: (event: MessageEvent) => void): void {
    this.listeners.set(type, listener)
  }

  close(): void {
    this.closed = true
  }

  emit(type: string, data: unknown): void {
    this.listeners.get(type)?.({ data: JSON.stringify(data) } as MessageEvent)
  }
}

describe('task event stream', () => {
  afterEach(() => {
    FakeEventSource.instances = []
  })

  it('hydrates state from hello and closes its source', () => {
    const states: unknown[] = []
    const handlers: TaskStreamHandlers = { onStatus: (state) => states.push(state) }
    const stream = createTaskStream(handlers, FakeEventSource)
    const source = FakeEventSource.instances[0]!

    expect(source.url).toBe('/api/task/stream')
    source.emit('hello', { state: 'idle', done: 0, total: 0 })
    expect(states).toEqual([{ state: 'idle', done: 0, total: 0 }])

    stream.close()
    expect(source.closed).toBe(true)
  })

  it('backs off after disconnect and does not reconnect after close', async () => {
    vi.useFakeTimers()
    const delays: number[] = []
    const stream = createTaskStream(
      {
        onStatus: () => undefined,
        onReconnectDelay: (delay) => delays.push(delay),
      },
      FakeEventSource,
    )
    const source = FakeEventSource.instances[0]!

    source.onerror?.()
    expect(source.closed).toBe(true)
    expect(delays).toEqual([1000])
    stream.close()
    await vi.advanceTimersByTimeAsync(1000)
    expect(FakeEventSource.instances).toHaveLength(1)
  })
})
