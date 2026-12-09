import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, UnavailableError, request } from '../src/api/client'
import { api } from '../src/api'
import { documentApi } from '../src/api/documents'
import { ORIGINAL_DEFAULT_PRESET } from '../src/lib/layout-presets'
import {
  createTaskStream,
  createDocumentStream,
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

  it('rejects an HTML SPA fallback even when the server returns HTTP 200', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('<!doctype html><html></html>', {
      status: 200,
      headers: { 'Content-Type': 'text/html; charset=utf-8' },
    })))

    await expect(request('/api/system/metrics')).rejects.toMatchObject({
      name: 'ApiError',
      status: 200,
      message: 'API endpoint returned HTML instead of JSON.',
    })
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

describe('document processing API', () => {
  it('keeps document processing actions on their independent API paths', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ state: 'running' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)
    const task = { doc_id: 'doc-123', formats: ['epub'], processing_profile: 'auto' }

    await documentApi.start(task)
    await documentApi.stop('doc-123')
    await documentApi.resume('doc-123')
    await documentApi.saveCorrections('doc-123', [{ page_number: 0, block_id: 'p0b0', text: 'corrected' }])

    expect(fetchMock.mock.calls.map(([url, init]) => [url, (init as RequestInit).method])).toEqual([
      ['/api/doc/start', 'POST'],
      ['/api/doc/stop?id=doc-123', 'POST'],
      ['/api/doc/resume?id=doc-123', 'POST'],
      ['/api/doc/corrections', 'POST'],
    ])
    expect(JSON.parse(fetchMock.mock.calls[0]![1]!.body as string)).toEqual(task)
    expect(JSON.parse(fetchMock.mock.calls[3]![1]!.body as string)).toMatchObject({ doc_id: 'doc-123' })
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

  it('uses dedicated local-model setup, device, status, and stop endpoints', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)

    await api.localModelDevices()
    await api.localModelCatalog()
    await api.localModelSetupStatus()
    await api.setupLocalModel('gpu:1')
    await api.setupLocalModel('auto', 'translategemma-4b')
    await api.stopLocalModel()

    expect(fetchMock.mock.calls.map(([url, init]) => [url, (init as RequestInit | undefined)?.method ?? 'GET'])).toEqual([
      ['/api/local-model/devices', 'GET'],
      ['/api/local-model/catalog', 'GET'],
      ['/api/local-model/setup/status', 'GET'],
      ['/api/local-model/setup', 'POST'],
      ['/api/local-model/setup', 'POST'],
      ['/api/local-model/stop', 'POST'],
    ])
    expect(JSON.parse(fetchMock.mock.calls[3]![1]!.body as string)).toEqual({ mode: 'gpu:1' })
    expect(JSON.parse(fetchMock.mock.calls[4]![1]!.body as string)).toEqual({
      mode: 'auto', model_key: 'translategemma-4b',
    })
  })

  it('manages saved cloud profiles through dedicated endpoints', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => new Response(JSON.stringify({
      schema: 'mollibrary-cloud-profiles-v1', active_id: 'provider-a', profiles: [],
    }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)
    const payload = { name: 'Provider A', api_base: 'https://example.test/v1' }

    await api.cloudProfiles()
    await api.createCloudProfile(payload)
    await api.updateCloudProfile('provider/a', { name: 'Provider A renamed' })
    await api.activateCloudProfile('provider/a')
    await api.deleteCloudProfile('provider/a')

    expect(fetchMock.mock.calls.map(([url, init]) => [url, (init as RequestInit | undefined)?.method ?? 'GET'])).toEqual([
      ['/api/cloud-profiles', 'GET'],
      ['/api/cloud-profiles', 'POST'],
      ['/api/cloud-profiles/provider%2Fa', 'PUT'],
      ['/api/cloud-profiles/provider%2Fa/activate', 'POST'],
      ['/api/cloud-profiles/provider%2Fa', 'DELETE'],
    ])
    expect(JSON.parse(fetchMock.mock.calls[1]![1]!.body as string)).toEqual(payload)
  })
})

describe('layout export API', () => {
  it('posts the selected EPUB and shared layout settings', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      ok: true, name: 'book_bilingual_layout_a1b2c3d4e5f6.epub',
    }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)
    const settings = ORIGINAL_DEFAULT_PRESET.settings

    await api.exportLayout('book_bilingual.epub', settings)

    expect(fetchMock).toHaveBeenCalledWith('/api/outputs/layout', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ name: 'book_bilingual.epub', settings }),
    }))
  })

  it('calls revealOutput and openOutput for generated files', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)

    await api.revealOutput('book_bilingual.epub')
    await api.openOutput({ kind: 'doc', doc_id: 'doc-1', fmt: 'epub' })

    expect(fetchMock.mock.calls.map(([url, init]) => [url, (init as RequestInit | undefined)?.method, (init as RequestInit | undefined)?.body])).toEqual([
      ['/api/outputs/reveal', 'POST', JSON.stringify({ kind: 'translation', name: 'book_bilingual.epub' })],
      ['/api/outputs/open', 'POST', JSON.stringify({ kind: 'doc', doc_id: 'doc-1', fmt: 'epub' })],
    ])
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

describe('document event stream', () => {
  afterEach(() => {
    FakeEventSource.instances = []
  })

  it('uses the independent stream and hydrates the document task snapshot', () => {
    const states: unknown[] = []
    const stream = createDocumentStream({ onStatus: (state) => states.push(state) }, FakeEventSource)
    const source = FakeEventSource.instances[0]!

    expect(source.url).toBe('/api/doc/stream')
    source.emit('hello', { state: 'awaiting_review', doc_id: 'doc-123' })
    expect(states).toEqual([{ state: 'awaiting_review', doc_id: 'doc-123' }])

    stream.close()
    expect(source.closed).toBe(true)
  })
})
