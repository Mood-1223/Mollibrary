export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public body?: unknown,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export class UnavailableError extends Error {
  constructor(message = 'network unavailable') {
    super(message)
    this.name = 'UnavailableError'
  }
}

export function errorDetail(data: unknown, fallback: string): string {
  if (data && typeof data === 'object' && !Array.isArray(data)) {
    const d = data as Record<string, unknown>
    if (typeof d.detail === 'string' && d.detail) return d.detail
    if (typeof d.error === 'string' && d.error) return d.error
  }
  return fallback
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, init)
  } catch {
    throw new UnavailableError()
  }
  let body: unknown = null
  const text = await res.text()
  const contentType = (res.headers.get('content-type') || '').split(';', 1)[0].trim().toLowerCase()
  const looksLikeHtml = /^\s*(?:<!doctype\s+html|<html\b)/i.test(text)
  if (res.ok && (contentType === 'text/html' || (!contentType && looksLikeHtml))) {
    // Some server-side SPA catch-alls respond with index.html and status 200
    // for API paths. Treat that as an API failure instead of fulfilled data.
    throw new ApiError(res.status, 'API endpoint returned HTML instead of JSON.')
  }
  if (text) {
    try {
      body = JSON.parse(text)
    } catch {
      body = text
    }
  }
  if (!res.ok) {
    throw new ApiError(res.status, errorDetail(body, `HTTP ${res.status}`), body)
  }
  return body as T
}

export type QueryValue = string | number | boolean | null | undefined

export function withQuery(
  path: string,
  params: Record<string, QueryValue>,
): string {
  const qs = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined) continue
    qs.set(key, String(value))
  }
  const suffix = qs.toString()
  return suffix ? `${path}?${suffix}` : path
}

export function get<T>(
  path: string,
  params?: Record<string, QueryValue>,
): Promise<T> {
  return request<T>(withQuery(path, params ?? {}))
}

export function post<T>(path: string, json?: unknown): Promise<T> {
  return request<T>(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(json ?? {}),
  })
}

export function put<T>(path: string, json: unknown): Promise<T> {
  return request<T>(path, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(json),
  })
}

export function del<T>(
  path: string,
  params?: Record<string, QueryValue>,
): Promise<T> {
  return request<T>(withQuery(path, params ?? {}), { method: 'DELETE' })
}

/** fetch 没有上传进度，上传走 XHR 以回报百分比进度。 */
export function uploadFile<T>(
  path: string,
  file: File,
  onProgress: (pct: number) => void,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', path)
    xhr.responseType = 'json'
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) {
        onProgress(Math.round((e.loaded / e.total) * 100))
      }
    }
    xhr.onload = () => {
      const body = xhr.response
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(body as T)
      } else {
        reject(new ApiError(xhr.status, errorDetail(body, `HTTP ${xhr.status}`), body))
      }
    }
    xhr.onerror = () => reject(new UnavailableError())
    const form = new FormData()
    form.append('file', file)
    xhr.send(form)
  })
}

export function downloadUrl(path: string, params: Record<string, string>): string {
  return withQuery(path, params)
}
