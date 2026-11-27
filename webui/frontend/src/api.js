const BASE = '/api'

async function req(path, opts = {}) {
  const res = await fetch(BASE + path, {
    headers: opts.body && !(opts.body instanceof FormData)
      ? { 'Content-Type': 'application/json' } : undefined,
    ...opts,
    body: opts.body && !(opts.body instanceof FormData) && typeof opts.body !== 'string'
      ? JSON.stringify(opts.body) : opts.body,
  })
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`
    try { msg = (await res.json()).detail || msg } catch { /* noop */ }
    throw new Error(msg)
  }
  return res.headers.get('content-type')?.includes('json') ? res.json() : res.text()
}

export const api = {
  info: () => req('/info'),
  languages: () => req('/languages'),
  books: () => req('/books'),
  upload: (file, onProgress) => {
    const fd = new FormData()
    fd.append('file', file)
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest()
      xhr.open('POST', BASE + '/books/upload')
      if (onProgress) xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total)
      xhr.onload = () => (xhr.status < 300 ? resolve(JSON.parse(xhr.responseText)) : reject(new Error(xhr.responseText)))
      xhr.onerror = () => reject(new Error('上传失败'))
      xhr.send(fd)
    })
  },
  delBook: (name) => req(`/books?name=${encodeURIComponent(name)}`, { method: 'DELETE' }),
  toc: (name) => req(`/books/toc?name=${encodeURIComponent(name)}`),

  config: () => req('/config'),
  saveConfig: (cfg) => req('/config', { method: 'PUT', body: cfg }),

  startTask: (payload) => req('/task/start', { method: 'POST', body: payload }),
  stopTask: () => req('/task/stop', { method: 'POST' }),
  taskStatus: () => req('/task/status'),
  taskLogs: (limit = 400) => req(`/task/logs?limit=${limit}`),
  taskHistory: () => req('/task/history'),

  schedule: () => req('/schedule'),
  saveSchedule: (s) => req('/schedule', { method: 'PUT', body: s }),

  testConnection: (p) => req('/test_connection', { method: 'POST', body: p }),
  fetchModels: (api_base, api_key) => req('/models/fetch', { method: 'POST', body: { api_base, api_key } }),
  outputs: () => req('/outputs'),
  downloadUrl: (name) => `${BASE}/download?name=${encodeURIComponent(name)}`,
}
