import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, UnavailableError, request } from '../src/api/client'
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
