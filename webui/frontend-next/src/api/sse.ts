import type { TaskProgressEvent, TaskStatus } from './types'

export interface TaskStreamHandlers {
  onStatus: (status: TaskStatus) => void
  onProgress?: (event: TaskProgressEvent) => void
  onLog?: (line: string) => void
  onOpen?: () => void
  onReconnectDelay?: (ms: number) => void
}

export interface TaskStreamHandle {
  close: () => void
}

export interface DocumentStreamHandlers {
  onStatus: (status: import('./documents').DocumentTaskStatus) => void
  onLog?: (event: Record<string, unknown>) => void
  onOpen?: () => void
  onReconnectDelay?: (ms: number) => void
}

type EventSourceCtor = new (url: string) => EventSourceLike

export interface EventSourceLike {
  close(): void
  onopen: (() => void) | null
  onerror: (() => void) | null
  addEventListener(type: string, listener: (ev: MessageEvent) => void): void
}

const BACKOFF_MS = [1000, 2000, 4000, 8000, 15000]

/** /api/task/stream 的 SSE 订阅：hello 事件同步一次全量状态，
 * 之后 status/progress/log 增量推送；断线按退避自动重连。 */
export function createTaskStream(
  handlers: TaskStreamHandlers,
  eventSourceImpl?: EventSourceCtor,
): TaskStreamHandle {
  const ES: EventSourceCtor = eventSourceImpl ?? (globalThis.EventSource as EventSourceCtor)
  let es: EventSourceLike | null = null
  let closed = false
  let attempt = 0
  let timer: ReturnType<typeof setTimeout> | null = null

  function parseData(ev: MessageEvent): Record<string, unknown> {
    try {
      const parsed: unknown = JSON.parse(String(ev.data))
      return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : {}
    } catch {
      return {}
    }
  }

  function connect(): void {
    if (closed) return
    es = new ES('/api/task/stream')
    es.onopen = () => {
      attempt = 0
      handlers.onOpen?.()
    }
    es.addEventListener('hello', (ev) => {
      handlers.onStatus(parseData(ev) as unknown as TaskStatus)
    })
    es.addEventListener('status', (ev) => {
      handlers.onStatus(parseData(ev) as unknown as TaskStatus)
    })
    es.addEventListener('progress', (ev) => {
      handlers.onProgress?.(parseData(ev) as unknown as TaskProgressEvent)
    })
    es.addEventListener('log', (ev) => {
      const data = parseData(ev)
      if (typeof data.line === 'string') handlers.onLog?.(data.line)
    })
    es.onerror = () => {
      es?.close()
      es = null
      if (closed) return
      const delay = BACKOFF_MS[Math.min(attempt, BACKOFF_MS.length - 1)]!
      attempt += 1
      handlers.onReconnectDelay?.(delay)
      timer = setTimeout(connect, delay)
    }
  }

  connect()

  return {
    close() {
      closed = true
      if (timer !== null) clearTimeout(timer)
      es?.close()
      es = null
    },
  }
}

/** /api/doc/stream is independent from translation progress and carries the document task snapshot. */
export function createDocumentStream(
  handlers: DocumentStreamHandlers,
  eventSourceImpl?: EventSourceCtor,
): TaskStreamHandle {
  const ES: EventSourceCtor = eventSourceImpl ?? (globalThis.EventSource as EventSourceCtor)
  let es: EventSourceLike | null = null
  let closed = false
  let attempt = 0
  let timer: ReturnType<typeof setTimeout> | null = null
  const backoff = [1000, 2000, 4000, 8000, 15000]

  function parse(ev: MessageEvent): Record<string, unknown> {
    try {
      const value: unknown = JSON.parse(String(ev.data))
      return value && typeof value === 'object' ? value as Record<string, unknown> : {}
    } catch {
      return {}
    }
  }

  function connect(): void {
    if (closed) return
    es = new ES('/api/doc/stream')
    es.onopen = () => { attempt = 0; handlers.onOpen?.() }
    const status = (ev: MessageEvent) => handlers.onStatus(parse(ev) as unknown as import('./documents').DocumentTaskStatus)
    es.addEventListener('hello', status)
    es.addEventListener('status', status)
    for (const name of ['log', 'progress', 'stage', 'page', 'qc', 'result', 'await_review', 'finished', 'fatal']) {
      es.addEventListener(name, (ev) => handlers.onLog?.({ type: name, ...parse(ev) }))
    }
    es.onerror = () => {
      es?.close()
      es = null
      if (closed) return
      const delay = backoff[Math.min(attempt, backoff.length - 1)]!
      attempt += 1
      handlers.onReconnectDelay?.(delay)
      timer = setTimeout(connect, delay)
    }
  }

  connect()
  return {
    close() {
      closed = true
      if (timer !== null) clearTimeout(timer)
      es?.close()
      es = null
    },
  }
}
