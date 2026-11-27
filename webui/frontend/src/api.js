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
  readTranslation: (name, preview, chapter = '') =>
    req(`/books/read?name=${encodeURIComponent(name)}&preview=${preview}&chapter=${encodeURIComponent(chapter)}`),
  bookTerms: (name) => req(`/books/terms?name=${encodeURIComponent(name)}`),
  saveTerms: (name, terms) => req('/books/terms', { method: 'PUT', body: { name, terms } }),
  deleteTerms: (name) => req(`/books/terms?name=${encodeURIComponent(name)}`, { method: 'DELETE' }),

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

  cache: () => req('/cache'),
  clearCache: (params) => req(
    `/cache?${params.all ? 'all=1' : `name=${encodeURIComponent(params.name)}`}`,
    { method: 'DELETE' }),

  // ---- 文档处理子系统（/api/doc/*）：与上面翻译接口完全分开，仅在「送到翻译书库」时复用 upload ----
  docInfo: () => req('/doc/info'),
  docUpload: (file, onProgress) => {
    const fd = new FormData()
    fd.append('file', file)
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest()
      xhr.open('POST', BASE + '/doc/upload')
      if (onProgress) xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total)
      xhr.onload = () => {
        let body = null
        try { body = JSON.parse(xhr.responseText) } catch { /* 非 JSON 时按状态码报错 */ }
        if (xhr.status < 300) resolve(body)
        else reject(new Error((body && body.detail) || xhr.responseText || `${xhr.status} ${xhr.statusText}`))
      }
      xhr.onerror = () => reject(new Error('上传失败'))
      xhr.send(fd)
    })
  },
  docList: (limit = 100) => req(`/doc/documents?limit=${encodeURIComponent(limit)}`),
  docAnalyze: (doc_id) => req('/doc/analyze', { method: 'POST', body: { doc_id } }),
  docStart: (payload) => req('/doc/start', { method: 'POST', body: payload }),
  docStatus: (id) => req(`/doc/status?id=${encodeURIComponent(id)}`),
  docStop: (id) => req(`/doc/stop?id=${encodeURIComponent(id)}`, { method: 'POST' }),
  docResume: (id) => req(`/doc/resume?id=${encodeURIComponent(id)}`, { method: 'POST' }),
  docLogs: (id, limit = 400) => req(`/doc/logs?id=${encodeURIComponent(id)}&limit=${encodeURIComponent(limit)}`),
  docPages: (id, p = {}) => {
    const q = new URLSearchParams({ id })
    if (p.from != null) q.set('from', p.from)
    if (p.limit != null) q.set('limit', p.limit)
    if (p.filter) q.set('filter', p.filter)
    if (p.offset != null) q.set('offset', p.offset)
    return req(`/doc/pages?${q.toString()}`)
  },
  docBlocks: (id, page) => req(`/doc/blocks?id=${encodeURIComponent(id)}&page=${encodeURIComponent(page)}`),
  // 下面两个返回 URL 字符串（给 :src / :href 用），与 downloadUrl 同一口径，不是 Promise
  docPageImageUrl: (id, page, dpi = 120) =>
    `${BASE}/doc/page_image?id=${encodeURIComponent(id)}&page=${encodeURIComponent(page)}&dpi=${encodeURIComponent(dpi)}`,
  docDownloadUrl: (id, fmt) =>
    `${BASE}/doc/download?id=${encodeURIComponent(id)}&fmt=${encodeURIComponent(fmt)}`,
  docSaveCorrection: (row) => req('/doc/correction', { method: 'PUT', body: {
    doc_id: row.doc_id, page_number: row.page_number, block_id: row.block_id,
    text: row.text, ...(row.note ? { note: row.note } : {}) } }),
  docSaveCorrections: (doc_id, rows) => req('/doc/corrections', { method: 'POST', body: { doc_id, rows } }),
  docDeleteCorrection: (doc_id, page, block_id) => req(
    `/doc/correction?doc_id=${encodeURIComponent(doc_id)}&page=${encodeURIComponent(page)}`
    + (block_id ? `&block_id=${encodeURIComponent(block_id)}` : ''),
    { method: 'DELETE' }),
  docProofread: (doc_id, pages) => req('/doc/proofread', { method: 'POST', body: pages ? { doc_id, pages } : { doc_id } }),
  docRevertLlm: (doc_id, page) => req('/doc/revert_llm', { method: 'POST', body: page == null ? { doc_id } : { doc_id, page } }),
  docPageStatus: (s) => req('/doc/page_status', { method: 'PUT', body: {
    doc_id: s.doc_id, page_number: s.page_number, status: s.status,
    ...(s.reason ? { reason: s.reason } : {}) } }),
  docBuild: (doc_id, formats) => req('/doc/build', { method: 'POST', body: formats ? { doc_id, formats } : { doc_id } }),
  docQc: (id) => req(`/doc/qc?id=${encodeURIComponent(id)}`),
  docDelete: (id, purge = false) => req(
    `/doc/document?id=${encodeURIComponent(id)}${purge ? '&purge=1' : ''}`, { method: 'DELETE' }),
}
