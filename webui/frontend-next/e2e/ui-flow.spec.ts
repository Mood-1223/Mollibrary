import { createHash } from 'node:crypto'
import { existsSync, readFileSync, writeFileSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import type { ScheduleStatus } from '../src/api'

const testRoot = process.env.MOLLIBRARY_E2E_ROOT
if (!testRoot) throw new Error('MOLLIBRARY_E2E_ROOT was not configured')

const sha256 = (bytes: Buffer): string => createHash('sha256').update(bytes).digest('hex')
const representativeViewports = [
  { width: 390, height: 844 },
  { width: 768, height: 1024 },
  { width: 1366, height: 768 },
  { width: 1920, height: 1080 },
]

async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  for (const viewport of representativeViewports) {
    await page.setViewportSize(viewport)
    await expect.poll(() => page.evaluate(() => {
      return document.documentElement.scrollWidth <= window.innerWidth
    })).toBe(true)
  }
  await page.setViewportSize({ width: 1366, height: 768 })
}

test('uploads a book and exports a zero-translation layout EPUB', async ({ page, request, baseURL }) => {
  if (!baseURL) throw new Error('Playwright baseURL is required')

  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
  })

  const translationRequests: string[] = []
  const externalRequests: string[] = []
  page.on('request', (requestEvent) => {
    const url = new URL(requestEvent.url())
    const path = url.pathname
    if (url.origin !== baseURL) externalRequests.push(url.origin)
    if (requestEvent.method() !== 'GET' && /^\/api\/(task\/|model\/verify|models\/fetch|test_connection)/.test(path)) {
      translationRequests.push(`${requestEvent.method()} ${path}`)
    }
  })

  const readiness = await request.get(`${baseURL}/next/`)
  expect(readiness.ok()).toBeTruthy()
  await page.goto('/next/library')
  await expect(page.getByRole('heading', { name: 'Library', exact: true })).toBeVisible()
  await page.locator('input[type="file"]').setInputFiles({
    name: 'browser-flow.epub',
    mimeType: 'application/epub+zip',
    buffer: readFileSync(join(testRoot, 'upload-sample.epub')),
  })
  await expect(page.getByText('Uploaded', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'Browser Upload Sample' }).first().click()
  await expect(page.getByText(/Author: E2E Fixture Author/)).toBeVisible()
  await expect(page.getByText('Chapter One', { exact: true })).toBeVisible()

  const sourceName = 'browser-flow_bilingual.epub'
  const sourceResponse = await request.get('/api/download', { params: { name: sourceName } })
  expect(sourceResponse.ok()).toBeTruthy()
  const sourceBefore = Buffer.from(await sourceResponse.body())
  const sourceHashBefore = sha256(sourceBefore)

  await page.getByRole('link', { name: 'Layout studio' }).click()
  await expect(page.getByRole('heading', { name: 'Layout studio' })).toBeVisible()
  const sourcePicker = page.getByLabel('Bilingual EPUB source')
  await sourcePicker.selectOption(sourceName)
  await expect(sourcePicker).toHaveValue(sourceName)
  await expect(page.getByRole('heading', { name: 'Bilingual EPUB reader' })).toBeVisible()
  await expect(page.locator('iframe')).toHaveCount(1)
  const singleScreen = page.locator('iframe').first().contentFrame()
  await expect(singleScreen.locator('body')).toContainText('A quiet room.')
  await expect(singleScreen.locator('body')).toContainText('A fixture footnote.')

  await page.getByRole('button', { name: 'Bilingual synced' }).click()
  await expect(page.locator('iframe')).toHaveCount(2)
  const sourceScreen = page.locator('iframe').nth(0).contentFrame()
  const translationScreen = page.locator('iframe').nth(1).contentFrame()
  await expect(sourceScreen.locator('.bilingual-source').first()).toBeVisible()
  await expect(sourceScreen.locator('.bilingual-translation').first()).toBeHidden()
  await expect(translationScreen.locator('.bilingual-source').first()).toBeHidden()
  await expect(translationScreen.locator('.bilingual-translation').first()).toBeVisible()

  await page.getByRole('button', { name: 'Layout compare' }).click()
  await expect(page.getByRole('button', { name: 'Screen 1 next page' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Screen 2 next page' })).toBeVisible()

  await page.getByLabel('Chapter').selectOption({ label: 'Chapter Two' })
  await expect(sourceScreen.locator('body')).toContainText('The map led to the old station.')
  await expect(translationScreen.locator('body')).toContainText('地图指向旧车站。')
  for (const screen of [sourceScreen, translationScreen]) {
    await expect(screen.locator('h1')).toHaveText('Chapter Two')
    await expect(screen.locator('table')).toContainText('Platform')
    await expect(screen.locator('table')).toContainText('8:10')
    await expect(screen.locator('body')).toContainText('A second chapter note.')
    const illustration = screen.locator('img[alt="Synthetic illustration"]')
    await expect(illustration).toBeVisible()
    await expect.poll(() => illustration.evaluate((image) => (image as HTMLImageElement).naturalWidth)).toBe(1)
  }

  const exportButton = page.getByRole('button', { name: 'Create layout EPUB' })
  await expect(exportButton).toBeEnabled()
  await exportButton.scrollIntoViewIfNeeded()
  const exportResponsePromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/outputs/layout'
      && response.request().method() === 'POST'
  }, { timeout: 8_000 })
  await exportButton.click({ timeout: 10_000 })
  const exportResponse = await exportResponsePromise
  expect(exportResponse.ok()).toBeTruthy()
  const result = await exportResponse.json() as { ok: boolean; name: string }
  expect(result.ok).toBe(true)
  expect(result.name).toMatch(/^browser-flow_bilingual_layout_[a-f0-9]{12}\.epub$/)
  await expect(page.getByRole('status').filter({ hasText: result.name })).toBeVisible()

  const sourceAfterResponse = await request.get('/api/download', { params: { name: sourceName } })
  const sourceAfter = Buffer.from(await sourceAfterResponse.body())
  expect(sha256(sourceAfter)).toBe(sourceHashBefore)

  const outputResponse = await request.get('/api/download', { params: { name: result.name } })
  expect(outputResponse.ok()).toBeTruthy()
  expect(outputResponse.headers()['content-type']).toContain('application/epub+zip')
  expect((await outputResponse.body()).byteLength).toBeGreaterThan(1000)
  expect(translationRequests).toEqual([])
  expect(externalRequests).toEqual([])
})

test('uploads, analyzes, and corrects a text PDF through the browser UI', async ({ page, request, baseURL }) => {
  test.setTimeout(120_000)
  if (!baseURL) throw new Error('Playwright baseURL is required')

  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
  })

  const externalRequests: string[] = []
  const modelRequests: string[] = []
  page.on('request', (requestEvent) => {
    const url = new URL(requestEvent.url())
    const path = url.pathname
    if (url.origin !== baseURL) externalRequests.push(requestEvent.url())
    if (requestEvent.method() !== 'GET' && /^\/api\/(task\/|model\/verify|models\/fetch|test_connection|doc\/proofread)/.test(path)) {
      modelRequests.push(`${requestEvent.method()} ${path}`)
    }
  })

  await page.goto('/next/documents')
  await expect(page.getByRole('heading', { name: 'Documents' })).toBeVisible()
  await expectNoHorizontalOverflow(page)
  await page.locator('input[type="file"]').setInputFiles({
    name: 'browser-review-sample.pdf',
    mimeType: 'application/pdf',
    buffer: readFileSync(join(testRoot, 'review-sample.pdf')),
  })
  await expect(page.getByRole('status').filter({ hasText: 'PDF uploaded.' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Analyze only' })).toBeEnabled()

  const analyzePromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/doc/analyze'
      && response.request().method() === 'POST'
  })
  await page.getByRole('button', { name: 'Analyze only' }).click()
  const analyzeResponse = await analyzePromise
  expect(analyzeResponse.ok()).toBeTruthy()
  expect((await analyzeResponse.json()).page_count).toBe(1)

  await page.getByLabel('Processing profile').selectOption('text')
  await page.getByLabel('Parser').selectOption('legacy')
  await page.getByLabel('OCR engine').selectOption('off')
  const startPromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/doc/start'
      && response.request().method() === 'POST'
  })
  await page.getByRole('button', { name: 'Start processing' }).click()
  const startResponse = await startPromise
  expect(startResponse.ok()).toBeTruthy()
  const started = await startResponse.json() as { doc_id: string }
  expect(started.doc_id).toMatch(/^[a-f0-9]{32}$/)
  expect(existsSync(join(testRoot, 'runs', 'doc_job_config.json'))).toBe(true)
  const documentsResponse = await request.get('/api/doc/documents')
  expect(documentsResponse.ok()).toBeTruthy()
  const documents = await documentsResponse.json() as {
    documents: Array<{ doc_id: string; source_pdf?: string }>
  }
  const uploadedDocument = documents.documents.find((document) => document.doc_id === started.doc_id)
  expect(uploadedDocument?.source_pdf).toContain(join(testRoot, 'documents', 'sources'))

  await expect.poll(async () => {
    const response = await request.get('/api/doc/status', { params: { id: started.doc_id } })
    if (!response.ok()) return `http-${response.status()}`
    return String((await response.json()).state)
  }, { timeout: 75_000, intervals: [250, 500, 1000] }).toMatch(/^completed(?:_with_warnings)?$/)

  await page.getByRole('button', { name: 'Review pages' }).click()
  await expect(page.getByRole('heading', { name: /Page review/ })).toBeVisible()
  await expect(page.getByText(/Synthetic PDF source text for browser review/).first()).toBeVisible()
  await expectNoHorizontalOverflow(page)
  const correctionEditor = page.locator('textarea').first()
  await expect(correctionEditor).toHaveValue(/Synthetic PDF source text for browser review/)
  await correctionEditor.fill('Corrected text saved from the browser review flow.')

  const correctionPromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/doc/corrections'
      && response.request().method() === 'POST'
  })
  await page.getByRole('button', { name: 'Save page' }).click()
  const correctionResponse = await correctionPromise
  expect(correctionResponse.ok()).toBeTruthy()
  expect((await correctionResponse.json()).saved).toBe(1)
  await expect(page.getByRole('status').filter({ hasText: 'Saved 1 text blocks.' })).toBeVisible()

  const reviewResponse = await request.get('/api/doc/blocks', {
    params: { id: started.doc_id, page: 0 },
  })
  expect(reviewResponse.ok()).toBeTruthy()
  const review = await reviewResponse.json() as {
    blocks: Array<{ effective_text?: string }>
  }
  expect(review.blocks.map((block) => block.effective_text)).toContain(
    'Corrected text saved from the browser review flow.',
  )

  const buildPromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/doc/build'
      && response.request().method() === 'POST'
  })
  await page.getByRole('button', { name: 'Build outputs' }).click()
  const buildResponse = await buildPromise
  expect(buildResponse.ok()).toBeTruthy()
  await expect.poll(async () => {
    const response = await request.get('/api/doc/status', { params: { id: started.doc_id } })
    if (!response.ok()) return `http-${response.status()}`
    return String((await response.json()).state)
  }, { timeout: 75_000, intervals: [250, 500, 1000] }).toMatch(/^completed(?:_with_warnings)?$/)

  const outputResponse = await request.get('/api/doc/download', {
    params: { id: started.doc_id, fmt: 'epub' },
  })
  expect(outputResponse.ok()).toBeTruthy()
  expect((await outputResponse.body()).byteLength).toBeGreaterThan(1000)
  expect(externalRequests).toEqual([])
  expect(modelRequests).toEqual([])
})

test('runs local RapidOCR on a scanned PDF and shows recognized text for review', async ({ page, request, baseURL }) => {
  test.setTimeout(120_000)
  test.skip(
    readFileSync(join(testRoot, 'rapidocr-ready.txt'), 'utf8').trim() !== '1',
    'Local RapidOCR model weights are not installed; the test will not download them.',
  )
  if (!baseURL) throw new Error('Playwright baseURL is required')

  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
  })

  const externalRequests: string[] = []
  const modelRequests: string[] = []
  page.on('request', (requestEvent) => {
    const url = new URL(requestEvent.url())
    const path = url.pathname
    if (url.origin !== baseURL) externalRequests.push(requestEvent.url())
    if (requestEvent.method() !== 'GET' && /^\/api\/(task\/|model\/verify|models\/fetch|test_connection|doc\/proofread)/.test(path)) {
      modelRequests.push(`${requestEvent.method()} ${path}`)
    }
  })

  await page.goto('/next/documents')
  await expect(page.getByRole('heading', { name: 'Documents' })).toBeVisible()
  await page.locator('input[type="file"]').setInputFiles({
    name: 'scan-sample.pdf',
    mimeType: 'application/pdf',
    buffer: readFileSync(join(testRoot, 'scan-sample.pdf')),
  })
  await expect(page.getByRole('status').filter({ hasText: 'PDF uploaded.' })).toBeVisible()
  const analyzePromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/doc/analyze'
      && response.request().method() === 'POST'
  })
  await page.getByRole('button', { name: 'Analyze only' }).click()
  const analyzeResponse = await analyzePromise
  expect(analyzeResponse.ok()).toBeTruthy()
  expect(Number((await analyzeResponse.json()).page_count)).toBeGreaterThan(0)

  await page.getByLabel('Processing profile').selectOption('scan')
  await page.getByLabel('Parser').selectOption('legacy')
  await page.getByLabel('OCR engine').selectOption('rapidocr')
  const startPromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/doc/start'
      && response.request().method() === 'POST'
  })
  await page.getByRole('button', { name: 'Start processing' }).click()
  const startResponse = await startPromise
  expect(startResponse.ok()).toBeTruthy()
  const started = await startResponse.json() as { doc_id: string }

  await expect.poll(async () => {
    const response = await request.get('/api/doc/status', { params: { id: started.doc_id } })
    if (!response.ok()) return `http-${response.status()}`
    return String((await response.json()).state)
  }, { timeout: 75_000, intervals: [250, 500, 1000] }).toMatch(/^completed(?:_with_warnings)?$/)

  const pagesResponse = await request.get('/api/doc/pages', {
    params: { id: started.doc_id, from: 0, limit: 10 },
  })
  expect(pagesResponse.ok()).toBeTruthy()
  const pageRows = await pagesResponse.json() as {
    pages: Array<{ ocr_state?: string; ocr_engine?: string }>
  }
  expect(pageRows.pages[0]?.ocr_state).toBe('done')
  expect(pageRows.pages[0]?.ocr_engine).toBe('rapidocr')

  const blocksResponse = await request.get('/api/doc/blocks', {
    params: { id: started.doc_id, page: 0 },
  })
  expect(blocksResponse.ok()).toBeTruthy()
  const result = await blocksResponse.json() as {
    blocks: Array<{ original_text?: string; confidence?: number | null }>
  }
  const recognized = result.blocks.map((block) => block.original_text || '').join(' ')
  expect(recognized).toContain('雾中来信')
  expect(recognized).toContain('测试作者著')
  expect(result.blocks.every((block) => Number(block.confidence) > 0.9)).toBe(true)

  await page.getByRole('button', { name: 'Review pages' }).click()
  await expect(page.getByRole('heading', { name: /Page review/ })).toBeVisible()
  await expect(page.getByText(/雾中来信/).first()).toBeVisible()
  expect(externalRequests).toEqual([])
  expect(modelRequests).toEqual([])
})

test('dashboard mounts without horizontal overflow across viewports, locales, and themes', async ({ page, baseURL }) => {
  if (!baseURL) throw new Error('Playwright baseURL is required')

  const outputName = 'e2e-dashboard-responsive-regression-long-but-valid-output-name_bilingual.epub'
  writeFileSync(
    join(testRoot, 'books', outputName),
    'placeholder bytes so the dashboard recent-outputs card lists this file\n',
  )

  const dashboardCombos = [
    { locale: 'en', theme: 'light', title: 'Overview', quickActions: ['Upload book', 'Merge bilingual book', 'Start translating'] },
    { locale: 'en', theme: 'dark', title: 'Overview', quickActions: ['Upload book', 'Merge bilingual book', 'Start translating'] },
    { locale: 'zh-CN', theme: 'light', title: '概览', quickActions: ['上传书籍', '合并双语书', '开始翻译'] },
    { locale: 'zh-CN', theme: 'dark', title: '概览', quickActions: ['上传书籍', '合并双语书', '开始翻译'] },
  ] as const

  for (const combo of dashboardCombos) {
    await page.goto('/next/')
    await page.evaluate((value) => {
      localStorage.setItem('mollibrary.ui.v1', JSON.stringify(value))
    }, { theme: combo.theme, locale: combo.locale })

    for (const viewport of representativeViewports) {
      await page.setViewportSize(viewport)
      await page.goto('/next/')

      await expect(page.locator('html')).toHaveAttribute('lang', combo.locale)
      if (combo.theme === 'dark') {
        await expect(page.locator('html')).toHaveClass(/(^|\s)dark(\s|$)/)
      } else {
        await expect(page.locator('html')).not.toHaveClass(/(^|\s)dark(\s|$)/)
      }

      await expect(page.getByRole('heading', { name: combo.title })).toBeVisible()
      for (const action of combo.quickActions) {
        await expect(page.getByRole('link', { name: action })).toBeVisible()
      }
      await expect(page.getByText(outputName)).toBeVisible()

      await expect.poll(() => page.evaluate(() => {
        return document.documentElement.scrollWidth <= window.innerWidth
      })).toBe(true)
    }
  }
})

test('all nine main routes stay visible without horizontal overflow across viewports, locales, and themes', async ({ page, baseURL }) => {
  test.setTimeout(300_000)
  if (!baseURL) throw new Error('Playwright baseURL is required')

  const routes = [
    { path: '/next/', title: { en: 'Overview', 'zh-CN': '概览' } },
    { path: '/next/library', title: { en: 'Library', 'zh-CN': '我的书库' } },
    { path: '/next/translate', title: { en: 'Translation Studio', 'zh-CN': '翻译工作台' } },
    { path: '/next/models', title: { en: 'Models and settings', 'zh-CN': '模型与设置' } },
    { path: '/next/schedule', title: { en: 'Queue and schedule', 'zh-CN': '队列与定时计划' } },
    { path: '/next/layout', title: { en: 'Layout studio', 'zh-CN': '排版工作台' } },
    { path: '/next/monitor', title: { en: 'System monitor', 'zh-CN': '运行监控' } },
    { path: '/next/documents', title: { en: 'Document processing', 'zh-CN': '文档处理' } },
    { path: '/next/settings', title: { en: 'Settings', 'zh-CN': '设置' } },
  ] as const

  const combos = [
    { locale: 'en', theme: 'light' },
    { locale: 'en', theme: 'dark' },
    { locale: 'zh-CN', theme: 'light' },
    { locale: 'zh-CN', theme: 'dark' },
  ] as const

  const routePath = (url: string): string => {
    try {
      return new URL(url).pathname
    } catch {
      return url
    }
  }
  const pageErrors: string[] = []
  page.on('pageerror', (error) => { pageErrors.push(`${routePath(page.url())}: ${error.message}`) })

  let checks = 0
  for (const combo of combos) {
    await page.setViewportSize({ width: 1366, height: 768 })
    await page.goto('/next/')
    await page.evaluate((value) => {
      localStorage.setItem('mollibrary.ui.v1', JSON.stringify(value))
    }, { theme: combo.theme, locale: combo.locale })

    for (const route of routes) {
      await page.goto(route.path)
      const heading = page.getByRole('heading', {
        name: route.title[combo.locale],
        level: 2,
      })

      await expect(heading).toBeVisible()
      await expect(page.locator('html')).toHaveAttribute('lang', combo.locale)
      if (combo.theme === 'dark') {
        await expect(page.locator('html')).toHaveClass(/(^|\s)dark(\s|$)/)
      } else {
        await expect(page.locator('html')).not.toHaveClass(/(^|\s)dark(\s|$)/)
      }
      // 溢出检查前让首轮 API 数据（书库/成品/指标/日志）渲染完成。
      await page.waitForTimeout(300)

      for (const viewport of representativeViewports) {
        await page.setViewportSize(viewport)
        await expect(heading).toBeVisible()
        let state = await page.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
        }))
        try {
          await expect.poll(async () => {
            state = await page.evaluate(() => ({
              scrollWidth: document.documentElement.scrollWidth,
              innerWidth: window.innerWidth,
            }))
            return state.scrollWidth <= state.innerWidth
          }).toBe(true)
        } catch {
          throw new Error(
            `Horizontal overflow on ${route.path} (${combo.locale}/${combo.theme}) at `
            + `${viewport.width}x${viewport.height}: `
            + `scrollWidth=${state.scrollWidth} > innerWidth=${state.innerWidth}`,
          )
        }
        checks += 1
      }
    }
  }

  expect(checks).toBe(144)
  expect(pageErrors).toEqual([])
})

test('edits an overnight schedule and saves an ordered translation queue', async ({ page, request, baseURL }) => {
  if (!baseURL) throw new Error('Playwright baseURL is required')

  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
    class IdleEventSource {
      onopen: (() => void) | null = null
      onerror: (() => void) | null = null
      addEventListener(): void {}
      close(): void {}
    }
    Object.defineProperty(window, 'EventSource', { configurable: true, value: IdleEventSource })
  })

  const savedRequests: Array<Record<string, unknown>> = []
  const translationRequests: string[] = []
  const mockJson = (body: unknown) => ({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(body),
  })

  // /api/schedule is served by the real production GET/PUT handlers against the
  // E2E temp root; only books/languages/config/task probing stay mocked here.
  await page.route('**/api/books', (route) => route.fulfill(mockJson([
    { name: 'Book One.epub', type: 'epub', size: 1000, mtime: 1, has_bilingual: false, has_temp: false, has_preview: false, bin_done: null, bin_corrupted: false, bin_error: null, terms_count: 0 },
    { name: 'Book Two.epub', type: 'epub', size: 2000, mtime: 2, has_bilingual: false, has_temp: false, has_preview: false, bin_done: null, bin_corrupted: false, bin_error: null, terms_count: 0 },
  ])))
  await page.route('**/api/languages', (route) => route.fulfill(mockJson([
    { code: 'en', name: 'English' },
    { code: 'zh-hans', name: 'Simplified Chinese' },
  ])))
  await page.route('**/api/config', (route) => route.fulfill(mockJson({
    cloud: { api_base: '', model_name: '', api_key: '', api_key_set: false, api_style: 'auto' },
    local: { available: false, active: false, api_base: '', model_name: '', device_label: '', verified_at: '', healthy: null, probe: '' },
    model_source: 'cloud', api_key: '', api_key_set: false, api_style: 'auto',
    language: 'zh-hans', source_language: 'auto', temperature: 1, translation_profile: 'standard',
    max_segment_chars: 320, single_sentence: false, single_translate: false,
    translation_first: false, glossary: false, use_context: true, translate_tags: 'p',
    translation_style: '', prompt: '', proxy: '',
  })))
  await page.route('**/api/task/status', (route) => route.fulfill(mockJson({
    state: 'idle', pid: null, book: null, resume_used: false, started_at: null, finished_at: null,
    done: 0, total: null, pct: null, rate: null, speed: null, eta: null, exit_code: null,
    started_by_scheduler: false, run_id: null, error_summary: null, cause: null, log_path: null,
  })))
  await page.route('**/api/task/logs**', (route) => route.fulfill(mockJson({ lines: [] })))
  await page.route('**/api/info', (route) => route.fulfill(mockJson({ version: 'e2e', timezone: 'Asia/Shanghai' })))
  page.on('request', (requestEvent) => {
    const url = new URL(requestEvent.url())
    const path = url.pathname
    if (path === '/api/schedule' && requestEvent.method() === 'PUT') {
      savedRequests.push(requestEvent.postDataJSON() as Record<string, unknown>)
    }
    if (requestEvent.method() !== 'GET' && /^\/api\/(task\/|model\/verify|models\/fetch|test_connection)/.test(path)) {
      translationRequests.push(`${requestEvent.method()} ${path}`)
    }
  })

  await page.goto('/next/schedule')
  await expect(page.getByRole('heading', { name: 'Queue and schedule' })).toBeVisible()
  const firstWindow = page.getByRole('group', { name: 'Window 1' })
  await firstWindow.getByLabel('Start time').fill('22:30')
  await firstWindow.getByLabel('End time').fill('06:15')
  await expect(firstWindow.getByText('Overnight window')).toBeVisible()
  await page.getByRole('button', { name: 'Save time window' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Schedule settings saved.' })).toBeVisible()

  const bookPicker = page.getByRole('combobox').first()
  await expect(bookPicker).toContainText('Book One.epub')
  await bookPicker.selectOption('Book One.epub')
  await page.getByRole('button', { name: 'Add to queue' }).click()
  await bookPicker.selectOption('Book Two.epub')
  await page.getByRole('button', { name: 'Add to queue' }).click()
  const queue = page.getByRole('list', { name: 'Scheduled translation queue' })
  const secondBook = queue.getByRole('listitem').filter({ hasText: 'Book Two.epub' })
  await secondBook.getByRole('button', { name: 'Move up' }).click()
  await expect(queue.locator('li').nth(0)).toContainText('Book Two.epub')
  await expect(queue.locator('li').nth(1)).toContainText('Book One.epub')

  const saveQueueResponse = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/schedule'
      && response.request().method() === 'PUT'
      && Array.isArray((response.request().postDataJSON() as Record<string, unknown>).queue)
  })
  await page.getByRole('button', { name: 'Save queue order' }).click()
  const queueResponse = await saveQueueResponse
  expect(queueResponse.ok()).toBeTruthy()
  await expect(page.getByRole('status').filter({ hasText: 'Queue saved.' })).toBeVisible()

  expect(savedRequests[0]).toMatchObject({
    weekdays: [1, 2, 3, 4, 5, 6, 7],
    windows: [{ start: '22:30', end: '06:15' }],
  })
  const queueSave = savedRequests.find((item) => Array.isArray(item.queue))
  const queuePayload = (queueSave?.queue ?? []) as Array<Record<string, unknown>>
  expect(queuePayload.map((item) => item.book)).toEqual(['Book Two.epub', 'Book One.epub'])
  expect(queuePayload.every((item) => !('api_key' in item) && !('resume' in item))).toBe(true)

  // Reload endpoint discards in-memory scheduler state and rebuilds from the
  // temp-root schedule.json, proving the saved plan survives a server restart.
  const reloadResponse = await request.post(`${baseURL}/api/schedule/reload`)
  expect(reloadResponse.ok()).toBeTruthy()
  const reloaded = await reloadResponse.json() as ScheduleStatus
  expect(reloaded.enabled).toBe(false)
  expect(reloaded.start).toBe('22:30')
  expect(reloaded.end).toBe('06:15')
  expect(reloaded.queue_index).toBe(0)
  expect(reloaded.task_book).toBe('Book Two.epub')
  expect(reloaded.queue.map((item) => item.book)).toEqual(['Book Two.epub', 'Book One.epub'])
  expect(reloaded.queue.map((item) => item.state)).toEqual(['current', 'pending'])

  const statusResponse = await request.get(`${baseURL}/api/schedule`)
  expect(statusResponse.ok()).toBeTruthy()
  const persisted = await statusResponse.json() as ScheduleStatus
  expect(persisted.start).toBe('22:30')
  expect(persisted.end).toBe('06:15')
  expect(persisted.queue.map((item) => item.book)).toEqual(['Book Two.epub', 'Book One.epub'])
  expect(persisted.queue.map((item) => item.state)).toEqual(['current', 'pending'])

  const scheduleFile = join(testRoot, 'schedule.json')
  expect(existsSync(scheduleFile)).toBe(true)
  const stored = JSON.parse(readFileSync(scheduleFile, 'utf8')) as {
    start: string
    end: string
    queue_index: number
    queue: Array<{ book: string }>
  }
  expect(stored.start).toBe('22:30')
  expect(stored.end).toBe('06:15')
  expect(stored.queue_index).toBe(0)
  expect(stored.queue.map((item) => item.book)).toEqual(['Book Two.epub', 'Book One.epub'])

  await page.reload()
  await expect(page.getByRole('heading', { name: 'Queue and schedule' })).toBeVisible()
  const reloadedWindow = page.getByRole('group', { name: 'Window 1' })
  await expect(reloadedWindow.getByLabel('Start time')).toHaveValue('22:30')
  await expect(reloadedWindow.getByLabel('End time')).toHaveValue('06:15')
  const reloadedQueue = page.getByRole('list', { name: 'Scheduled translation queue' })
  await expect(reloadedQueue.locator('li').nth(0)).toContainText('Book Two.epub')
  await expect(reloadedQueue.locator('li').nth(0)).toContainText('Current / next')
  await expect(reloadedQueue.locator('li').nth(1)).toContainText('Book One.epub')
  await expect(reloadedQueue.locator('li').nth(1)).toContainText('Waiting')

  expect(translationRequests).toEqual([])
})

test('selects run days, manages multiple windows, and persists them through the production API', async ({ page, request, baseURL }) => {
  if (!baseURL) throw new Error('Playwright baseURL is required')

  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
    class IdleEventSource {
      onopen: (() => void) | null = null
      onerror: (() => void) | null = null
      addEventListener(): void {}
      close(): void {}
    }
    Object.defineProperty(window, 'EventSource', { configurable: true, value: IdleEventSource })
  })

  const savedRequests: Array<Record<string, unknown>> = []
  const translationRequests: string[] = []
  const mockJson = (body: unknown) => ({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(body),
  })
  await page.route('**/api/books', (route) => route.fulfill(mockJson([])))
  await page.route('**/api/languages', (route) => route.fulfill(mockJson([])))
  await page.route('**/api/config', (route) => route.fulfill(mockJson({
    cloud: { api_base: '', model_name: '', api_key: '', api_key_set: false, api_style: 'auto' },
    local: { available: false, active: false, api_base: '', model_name: '', device_label: '', verified_at: '', healthy: null, probe: '' },
    model_source: 'cloud', api_key: '', api_key_set: false, api_style: 'auto',
    language: 'zh-hans', source_language: 'auto', temperature: 1, translation_profile: 'standard',
    max_segment_chars: 320, single_sentence: false, single_translate: false,
    translation_first: false, glossary: false, use_context: true, translate_tags: 'p',
    translation_style: '', prompt: '', proxy: '',
  })))
  await page.route('**/api/task/status', (route) => route.fulfill(mockJson({
    state: 'idle', pid: null, book: null, resume_used: false, started_at: null, finished_at: null,
    done: 0, total: null, pct: null, rate: null, speed: null, eta: null, exit_code: null,
    started_by_scheduler: false, run_id: null, error_summary: null, cause: null, log_path: null,
  })))
  await page.route('**/api/task/logs**', (route) => route.fulfill(mockJson({ lines: [] })))
  page.on('request', (requestEvent) => {
    const url = new URL(requestEvent.url())
    if (url.pathname === '/api/schedule' && requestEvent.method() === 'PUT') {
      savedRequests.push(requestEvent.postDataJSON() as Record<string, unknown>)
    }
    if (requestEvent.method() !== 'GET' && /^\/api\/(task\/|model\/verify|models\/fetch|test_connection)/.test(url.pathname)) {
      translationRequests.push(`${requestEvent.method()} ${url.pathname}`)
    }
  })

  await page.goto('/next/schedule')
  await expect(page.getByRole('heading', { name: 'Queue and schedule' })).toBeVisible()
  await expect(page.getByRole('group', { name: 'Window 1' })).toBeVisible()
  // 第一个窗口来自上一测试落盘的 22:30–06:15，改为清晨窗口；再加一个跨午夜窗口。
  const windowOne = page.getByRole('group', { name: 'Window 1' })
  await windowOne.getByLabel('Start time').fill('02:30')
  await windowOne.getByLabel('End time').fill('05:00')
  await expect(windowOne.getByText('Window length: 2h 30m')).toBeVisible()

  await page.getByRole('button', { name: 'Add window' }).click()
  const windowTwo = page.getByRole('group', { name: 'Window 2' })
  await expect(windowTwo.getByLabel('Start time')).toHaveValue('22:00')
  await expect(windowTwo.getByLabel('End time')).toHaveValue('02:00')
  await expect(windowTwo.getByText('Overnight window')).toBeVisible()

  // 与窗口一重叠（03:00 落在 02:30–05:00 内）：客户端阻止保存并提示。
  await windowTwo.getByLabel('Start time').fill('03:00')
  await expect(page.getByText('Run windows must not overlap', { exact: false })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Save time window' })).toBeDisabled()
  await windowTwo.getByLabel('Start time').fill('22:00')
  await expect(page.getByText('Run windows must not overlap', { exact: false })).toHaveCount(0)

  // 清晨窗与跨午夜窗相邻不重叠；保存前仅保留 Mon/Wed/Fri。
  for (const day of ['Tue', 'Thu', 'Sat', 'Sun']) {
    await page.getByRole('checkbox', { name: day }).uncheck()
  }
  await expect(page.getByRole('checkbox', { name: 'Mon' })).toBeChecked()
  await expect(page.getByRole('checkbox', { name: 'Tue' })).not.toBeChecked()

  await page.getByRole('button', { name: 'Save time window' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Schedule settings saved.' })).toBeVisible()
  expect(savedRequests.at(-1)).toMatchObject({
    weekdays: [1, 3, 5],
    windows: [{ start: '02:30', end: '05:00' }, { start: '22:00', end: '02:00' }],
  })

  // 窄屏可用：390px 下无横向溢出，第二窗口仍可见。
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.getByRole('group', { name: 'Window 2' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => {
    return document.documentElement.scrollWidth <= window.innerWidth
  })).toBe(true)
  await page.setViewportSize({ width: 1366, height: 768 })

  await page.getByRole('group', { name: 'Window 2' }).getByRole('button', { name: 'Remove window' }).click()
  await expect(page.getByRole('group', { name: 'Window 2' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Add window' }).click()
  await expect(page.getByRole('group', { name: 'Window 2' })).toBeVisible()

  // 生产 GET：对外镜像第一窗口，windows/weekdays 为完整状态。
  const statusResponse = await request.get(`${baseURL}/api/schedule`)
  expect(statusResponse.ok()).toBeTruthy()
  const persisted = await statusResponse.json() as ScheduleStatus
  expect(persisted.weekdays).toEqual([1, 3, 5])
  expect(persisted.windows).toEqual([{ start: '02:30', end: '05:00' }, { start: '22:00', end: '02:00' }])
  expect(persisted.start).toBe('02:30')
  expect(persisted.end).toBe('05:00')

  // 重载调度器后（等价服务重启）再 GET，计划状态原样恢复。
  const reloadResponse = await request.post(`${baseURL}/api/schedule/reload`)
  expect(reloadResponse.ok()).toBeTruthy()
  const reloaded = await reloadResponse.json() as ScheduleStatus
  expect(reloaded.weekdays).toEqual([1, 3, 5])
  expect(reloaded.windows).toEqual([{ start: '02:30', end: '05:00' }, { start: '22:00', end: '02:00' }])

  const scheduleFile = join(testRoot, 'schedule.json')
  expect(existsSync(scheduleFile)).toBe(true)
  const stored = JSON.parse(readFileSync(scheduleFile, 'utf8')) as {
    weekdays: number[]
    windows: Array<{ start: string; end: string }>
    start: string
    end: string
  }
  expect(stored.weekdays).toEqual([1, 3, 5])
  expect(stored.windows).toEqual([{ start: '02:30', end: '05:00' }, { start: '22:00', end: '02:00' }])
  expect(stored.start).toBe('02:30')
  expect(stored.end).toBe('05:00')

  // 刷新页面：表单从生产 API 回读两个窗口与所选星期。
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Queue and schedule' })).toBeVisible()
  const readbackOne = page.getByRole('group', { name: 'Window 1' })
  await expect(readbackOne.getByLabel('Start time')).toHaveValue('02:30')
  await expect(readbackOne.getByLabel('End time')).toHaveValue('05:00')
  const readbackTwo = page.getByRole('group', { name: 'Window 2' })
  await expect(readbackTwo.getByLabel('Start time')).toHaveValue('22:00')
  await expect(readbackTwo.getByLabel('End time')).toHaveValue('02:00')
  for (const day of ['Mon', 'Wed', 'Fri']) {
    await expect(page.getByRole('checkbox', { name: day })).toBeChecked()
  }
  for (const day of ['Tue', 'Thu', 'Sat', 'Sun']) {
    await expect(page.getByRole('checkbox', { name: day })).not.toBeChecked()
  }

  expect(translationRequests).toEqual([])
})

test('clears a nonempty book cache only after confirmation and preserves the final output', async ({ page, baseURL }) => {
  if (!baseURL) throw new Error('Playwright baseURL is required')

  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
  })
  const sourceName = 'cache-cleanup-fixture.epub'
  const finalName = 'cache-cleanup-fixture_bilingual.epub'
  const cacheFiles = [
    join(testRoot, 'books', '.cache-cleanup-fixture.temp.bin'),
    join(testRoot, 'books', '.cache-cleanup-fixture.terms.json'),
    join(testRoot, 'books', 'cache-cleanup-fixture_bilingual_temp.epub'),
  ]
  writeFileSync(join(testRoot, 'books', sourceName), readFileSync(join(testRoot, 'upload-sample.epub')))
  writeFileSync(join(testRoot, 'books', finalName), 'final bilingual output sentinel')
  cacheFiles.forEach((path, index) => writeFileSync(path, `synthetic cache part ${index}`))

  const translationRequests: string[] = []
  page.on('request', (requestEvent) => {
    const path = new URL(requestEvent.url()).pathname
    if (requestEvent.method() !== 'GET' && /^\/api\/(task\/|model\/verify|models\/fetch|test_connection)/.test(path)) {
      translationRequests.push(`${requestEvent.method()} ${path}`)
    }
  })

  await page.goto('/next/settings')
  await expect(page.getByRole('heading', { name: 'Settings', exact: true })).toBeVisible()
  await expect(page.getByText(sourceName, { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Clear all' })).toBeEnabled()

  const clearBook = page.getByRole('button', { name: `Clear cache for ${sourceName}` })
  await clearBook.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('heading', { name: 'Clear this book’s translation cache?' })).toBeVisible()
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(dialog).toHaveCount(0)
  expect(cacheFiles.every((path) => existsSync(path))).toBe(true)

  await clearBook.click()
  const clearResponsePromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/cache'
      && response.request().method() === 'DELETE'
  })
  await page.getByRole('dialog').getByRole('button', { name: 'Clear cache' }).click()
  const clearResponse = await clearResponsePromise
  expect(clearResponse.ok()).toBeTruthy()
  expect(await clearResponse.json()).toMatchObject({ books: [], grand_total: 0 })
  await expect(page.getByText('No removable translation cache was found.')).toBeVisible()
  expect(cacheFiles.every((path) => !existsSync(path))).toBe(true)
  expect(existsSync(join(testRoot, 'books', sourceName))).toBe(true)
  expect(existsSync(join(testRoot, 'books', finalName))).toBe(true)
  expect(translationRequests).toEqual([])
})

test('switches cloud providers without exposing saved or carrying unsaved API keys', async ({ page, request, baseURL }) => {
  if (!baseURL) throw new Error('Playwright baseURL is required')

  const savedKey = 'mollibrary-e2e-saved-key-must-not-leak'
  const unsavedKey = 'mollibrary-e2e-unsaved-key-must-not-carry'
  const seed = await request.put(`${baseURL}/api/cloud-profiles/default`, {
    data: {
      api_base: 'https://provider-a.invalid/v1',
      model_name: 'provider-a-model',
      api_key: savedKey,
      api_style: 'openai',
    },
  })
  expect(seed.ok()).toBeTruthy()
  expect(JSON.stringify(await seed.json())).not.toContain(savedKey)

  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
    class IdleEventSource {
      onopen: (() => void) | null = null
      onerror: (() => void) | null = null
      addEventListener(): void {}
      close(): void {}
    }
    Object.defineProperty(window, 'EventSource', { configurable: true, value: IdleEventSource })
  })

  const requestBodies: string[] = []
  const responseBodies: Array<Promise<string>> = []
  const externalRequests: string[] = []
  const modelRequests: string[] = []
  page.on('request', (requestEvent) => {
    const url = new URL(requestEvent.url())
    const path = url.pathname
    if (url.origin !== baseURL) externalRequests.push(requestEvent.url())
    if (path.startsWith('/api/config') || path.startsWith('/api/cloud-profiles')) {
      const body = requestEvent.postData()
      if (body) requestBodies.push(body)
    }
    if (requestEvent.method() !== 'GET' && /^\/api\/(task\/|model\/verify|models\/fetch|test_connection)/.test(path)) {
      modelRequests.push(`${requestEvent.method()} ${path}`)
    }
  })
  page.on('response', (response) => {
    const path = new URL(response.url()).pathname
    if (path.startsWith('/api/config') || path.startsWith('/api/cloud-profiles')) {
      responseBodies.push(response.text().catch(() => ''))
    }
  })

  await page.goto('/next/models')
  await expect(page.getByRole('heading', { name: 'Models and settings' })).toBeVisible()
  const apiKeyInput = page.locator('input[type="password"]')
  await expect(apiKeyInput).toHaveValue('')
  await expect(apiKeyInput).toHaveAttribute('placeholder', 'A key is saved; enter a new key to replace it')
  await expect(page.getByText('A cloud API key is saved on the server.')).toBeVisible()

  await page.getByLabel('New provider name').fill('Secondary')
  const createResponsePromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/cloud-profiles'
      && response.request().method() === 'POST'
  })
  await page.getByRole('button', { name: 'Add provider' }).click()
  const createResponse = await createResponsePromise
  expect(createResponse.ok()).toBeTruthy()
  const created = await createResponse.json() as {
    profiles: Array<{ id: string; name: string; api_key: string; api_key_set: boolean }>
  }
  const secondary = created.profiles.find((profile) => profile.name === 'Secondary')
  expect(secondary).toBeDefined()
  expect(secondary?.api_key_set).toBe(false)

  await apiKeyInput.fill(unsavedKey)
  const activationResponsePromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === `/api/cloud-profiles/${secondary!.id}/activate`
      && response.request().method() === 'POST'
  })
  await page.getByLabel('Saved providers').selectOption(secondary!.id)
  const activationResponse = await activationResponsePromise
  expect(activationResponse.ok()).toBeTruthy()
  await expect(page.getByRole('status').filter({ hasText: 'Provider activated.' })).toBeVisible()
  await expect(apiKeyInput).toHaveValue('')
  await expect(apiKeyInput).toHaveAttribute('placeholder', 'Enter a cloud API key')

  await page.locator('input[type="url"]').fill('https://provider-b.invalid/v1')
  await page.locator('input[list="available-models"]').fill('provider-b-model')
  const saveConfigPromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/config'
      && response.request().method() === 'PUT'
  })
  await page.getByRole('button', { name: 'Save settings' }).click()
  const saveConfig = await saveConfigPromise
  expect(saveConfig.ok()).toBeTruthy()
  await expect(page.getByRole('status').filter({ hasText: 'Settings saved.' })).toBeVisible()
  await expect(apiKeyInput).toHaveValue('')

  const finalProfiles = await request.get(`${baseURL}/api/cloud-profiles`)
  expect(finalProfiles.ok()).toBeTruthy()
  const finalData = await finalProfiles.json() as {
    profiles: Array<{ id: string; api_base: string; model_name: string; api_key: string; api_key_set: boolean }>
  }
  const savedDefault = finalData.profiles.find((profile) => profile.id === 'default')
  const savedSecondary = finalData.profiles.find((profile) => profile.id === secondary!.id)
  expect(savedDefault?.api_key_set).toBe(true)
  expect(savedDefault?.api_key).not.toBe(savedKey)
  expect(savedSecondary).toMatchObject({ api_base: 'https://provider-b.invalid/v1', model_name: 'provider-b-model' })
  expect(savedSecondary?.api_key_set).toBe(false)

  const defaultActivationPromise = page.waitForResponse((response) => {
    return new URL(response.url()).pathname === '/api/cloud-profiles/default/activate'
      && response.request().method() === 'POST'
  })
  await page.getByLabel('Saved providers').selectOption('default')
  expect((await defaultActivationPromise).ok()).toBeTruthy()
  await expect(page.getByRole('status').filter({ hasText: 'Provider activated.' })).toBeVisible()
  await page.goto('/next/settings')
  await expect(page.getByRole('heading', { name: 'Settings', exact: true })).toBeVisible()
  const downloadPromise = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Export settings' }).click()
  const download = await downloadPromise
  const downloadPath = await download.path()
  expect(downloadPath).toBeTruthy()
  const backup = JSON.parse(readFileSync(downloadPath!, 'utf8')) as {
    settings?: { cloud?: Record<string, unknown> }
  }
  expect(JSON.stringify(backup)).not.toContain(savedKey)
  expect(backup.settings?.cloud).not.toHaveProperty('api_key')

  expect(requestBodies.join('\n')).not.toContain(savedKey)
  expect(requestBodies.join('\n')).not.toContain(unsavedKey)
  const responseText = (await Promise.all(responseBodies)).join('\n')
  expect(responseText).not.toContain(savedKey)
  expect(responseText).not.toContain(unsavedKey)
  expect(externalRequests).toEqual([])
  expect(modelRequests).toEqual([])
})

test('manages layout studio presets in browser storage without any model call', async ({ page, baseURL }) => {
  if (!baseURL) throw new Error('Playwright baseURL is required')

  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
  })

  const externalRequests: string[] = []
  const modelRequests: string[] = []
  page.on('request', (requestEvent) => {
    const url = new URL(requestEvent.url())
    const path = url.pathname
    if (url.origin !== baseURL) externalRequests.push(requestEvent.url())
    if (requestEvent.method() !== 'GET' && /^\/api\/(task\/|model\/verify|models\/fetch|test_connection)/.test(path)) {
      modelRequests.push(`${requestEvent.method()} ${path}`)
    }
  })

  const customName = 'Browser flow preset'
  const previewSource = 'The room was quiet. Rain tapped against the window.'
  const previewTranslation = '房间里很安静。雨点敲打着窗户。'
  const presetPicker = page.getByLabel('Current preset')
  const saveChanges = page.getByRole('button', { name: 'Save changes' })
  const deletePreset = page.getByRole('button', { name: 'Delete preset' })
  const readingOrder = page.getByLabel('Reading order')
  const preview = page.locator('article').filter({ has: page.getByRole('heading', { name: 'A Rainy Evening' }) })
  const storedPresets = async () => await page.evaluate(() => {
    const raw = localStorage.getItem('mollibrary.layout-presets.v1')
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed)
      ? parsed as Array<{ id: string; name: string; settings: { readingOrder: string } }>
      : []
  })

  await page.goto('/next/layout')
  await expect(page.getByRole('heading', { name: 'Layout studio' })).toBeVisible()

  // A fresh context only knows the protected Original default.
  await expect(presetPicker).toHaveValue('original-default')
  await expect(presetPicker.locator('option:checked')).toHaveText('Original default')
  await expect(saveChanges).toBeDisabled()
  await expect(deletePreset).toBeDisabled()
  expect(await storedPresets()).toEqual([])

  await expect(readingOrder).toHaveValue('source-first')
  await expect(preview.getByText(previewSource)).toBeVisible()
  await expect(preview.getByText(previewTranslation)).toBeVisible()

  await readingOrder.selectOption('translation-only')
  await expect(readingOrder).toHaveValue('translation-only')
  await expect(preview.getByText(previewSource)).toHaveCount(0)
  await expect(preview.getByText(previewTranslation)).toBeVisible()
  // The draft is dirty, but the protected default still refuses to be saved or deleted.
  await expect(saveChanges).toBeDisabled()
  await expect(deletePreset).toBeDisabled()

  await page.getByPlaceholder('Name for the new preset').fill(customName)
  await page.getByRole('button', { name: 'Save as new' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Preset saved.' })).toBeVisible()
  await expect(presetPicker).not.toHaveValue('original-default')
  const customId = await presetPicker.inputValue()
  expect(customId).not.toBe('original-default')
  await expect(presetPicker.locator('option:checked')).toHaveText(customName)
  await expect(readingOrder).toHaveValue('translation-only')
  await expect(saveChanges).toBeEnabled()
  await expect(deletePreset).toBeEnabled()
  const stored = await storedPresets()
  expect(stored).toHaveLength(1)
  expect(stored[0]?.id).toBe(customId)
  expect(stored[0]?.name).toBe(customName)
  expect(stored[0]?.settings.readingOrder).toBe('translation-only')

  await page.reload()
  await expect(page.getByRole('heading', { name: 'Layout studio' })).toBeVisible()
  await expect(presetPicker).toHaveValue('original-default')
  await presetPicker.selectOption({ label: customName })
  await expect(readingOrder).toHaveValue('translation-only')
  await expect(saveChanges).toBeEnabled()
  await expect(deletePreset).toBeEnabled()

  await readingOrder.selectOption('source-first')
  await saveChanges.click()
  await expect(page.getByRole('status').filter({ hasText: 'Preset saved.' })).toBeVisible()
  const edited = await storedPresets()
  expect(edited).toHaveLength(1)
  expect(edited[0]?.id).toBe(customId)
  expect(edited[0]?.settings.readingOrder).toBe('source-first')

  await page.reload()
  await expect(page.getByRole('heading', { name: 'Layout studio' })).toBeVisible()
  await expect(presetPicker).toHaveValue('original-default')
  await presetPicker.selectOption({ label: customName })
  await expect(readingOrder).toHaveValue('source-first')

  await deletePreset.click()
  await expect(page.getByRole('status').filter({ hasText: 'Preset deleted.' })).toBeVisible()
  await expect(presetPicker).toHaveValue('original-default')
  await expect(presetPicker.locator('option:checked')).toHaveText('Original default')
  await expect(saveChanges).toBeDisabled()
  await expect(deletePreset).toBeDisabled()
  expect(await storedPresets()).toEqual([])

  await page.reload()
  await expect(page.getByRole('heading', { name: 'Layout studio' })).toBeVisible()
  await expect(presetPicker).toHaveValue('original-default')
  await expect(presetPicker.locator('option:checked')).toHaveText('Original default')
  await expect(saveChanges).toBeDisabled()
  await expect(deletePreset).toBeDisabled()
  expect(await storedPresets()).toEqual([])

  expect(modelRequests).toEqual([])
  expect(externalRequests).toEqual([])
})

test('a bilingual upload opens in Layout Studio and stays out of source books', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
  })
  const name = 'external-edition_bilingual.epub'
  await page.goto('/next/library')
  await page.locator('input[type="file"]').setInputFiles({
    name, mimeType: 'application/epub+zip',
    buffer: readFileSync(join(testRoot, 'books', 'browser-flow_bilingual.epub')),
  })
  await expect(page.getByText(/Imported as a bilingual edition/)).toBeVisible()
  await page.getByRole('link', { name: 'Open imported EPUB in Layout Studio' }).click()
  await expect(page.getByLabel('Bilingual EPUB source')).toHaveValue(name)
  await page.reload()
  await expect(page.getByLabel('Bilingual EPUB source')).toHaveValue(name)
  const books = await (await page.request.get('/api/books')).json() as {name: string}[]
  expect(books.map(book => book.name)).not.toContain(name)
})

test('indexes books, exports Japanese ruby, rolls back a translation and restores trash', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
  })
  const name = 'Tokyo reading.txt'
  const source = join(testRoot, 'books', name)
  const output = join(testRoot, 'books', 'Tokyo reading_bilingual.txt')
  writeFileSync(source, '東京でパンを食べる。\nアルバイトの後で、アイスクリームを買った。')
  writeFileSync(output, 'First edition')
  await page.goto('/next/library')
  const button = (text: string) => page.getByRole('button', { name: text, exact: true })
  const confirm = async (text: string) => {
    await page.getByRole('dialog').getByRole('button', { name: text, exact: true }).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
  }
  await button('Rebuild index').click()
  await expect(page.getByText(/^Indexed \d+ books/)).toBeVisible()
  await page.getByRole('searchbox').fill('tokyo')
  await page.getByRole('link', { name: 'Tokyo reading', exact: true }).first().click()
  await page.getByRole('button', { name: /Japanese reading aids/ }).click()
  const preview = page.getByRole('region', { name: 'Reading preview' })
  await expect(preview.locator('rt', { hasText: 'とうきょう' })).toBeVisible()
  await expect(preview.locator('rt', { hasText: 'Arbeit' })).toBeVisible()
  await expectNoHorizontalOverflow(page)
  await button('Review chapter locally').click()
  await expect(page.getByText(/Reviewed 0 choices/)).toBeVisible()
  await page.getByRole('checkbox', { name: 'Hiragana readings' }).uncheck()
  await expect(preview.locator('rt', { hasText: 'とうきょう' })).toHaveCount(0)
  await expect(preview.locator('rt', { hasText: 'Arbeit' })).toBeVisible()
  const event = page.waitForEvent('download')
  await button('Export study EPUB').click()
  expect((await event).suggestedFilename()).toBe('Tokyo reading_ja-reading.epub')
  await button('Save version').click()
  await page.getByPlaceholder('Version note (optional)').fill('Proofread')
  await confirm('Save version')
  await expect(page.getByText('Proofread', { exact: true })).toBeVisible()
  writeFileSync(output, 'Later edits')
  await button('Restore version').click()
  await confirm('Restore version')
  await expect(page.getByText('Backup', { exact: true })).toBeVisible()
  expect(readFileSync(output, 'utf8')).toBe('First edition')
  await button('Move to trash Tokyo reading').click()
  await confirm('Move to trash')
  await page.getByRole('button', { name: /Trash 1/ }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  await expectNoHorizontalOverflow(page)
  expect(existsSync(source)).toBe(false)
  await button('Restore book').click()
  await expect(page.getByText('Trash is empty')).toBeVisible()
  expect(readFileSync(output, 'utf8')).toBe('First edition')
  await page.getByRole('button', { name: /All books/ }).click()
  await button('Move to trash Tokyo reading').click()
  await confirm('Move to trash')
  await button('Undo').click()
  await expect(button('Move to trash Tokyo reading')).toBeAttached()
  await button('Move to trash Tokyo reading').click()
  await confirm('Move to trash')
  await page.getByRole('button', { name: /Trash 1/ }).click()
  await button('Delete permanently').click()
  await confirm('Delete permanently')
  await expect(page.getByText('Trash is empty')).toBeVisible()
  expect(existsSync(source)).toBe(false)
})

test('saves and restores unfinished progress independently of the final translation', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en', effect: 'off' }))
  })
  const book = 'Progress sample.txt'
  const cp = join(testRoot, 'books', '.' + book + '.progress.bin')
  writeFileSync(join(testRoot, 'books', book), 'One\nTwo\nThree')
  writeFileSync(cp, 'Uno\nDos')
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const confirm = (name: string) => page.getByRole('dialog').getByRole('button', { name, exact: true }).click()
  await page.goto('/next/books/' + encodeURIComponent(book))
  await button('Save progress').click()
  await page.getByPlaceholder('Version note (optional)').fill('Halfway')
  await confirm('Save progress')
  await expect(page.getByText('Halfway', { exact: true })).toBeVisible()
  writeFileSync(cp, 'Un')
  await button('Restore progress').click()
  await confirm('Restore progress')
  await expect(page.getByText(/Progress restored/)).toBeVisible()
  await expect(button('Restore progress')).toHaveCount(2)
  expect(readFileSync(cp, 'utf8')).toBe('Uno\nDos')
  const clean = await page.request.delete('/api/cache', { params: { name: book } })
  expect(clean.ok()).toBeTruthy()
})

test('short Japanese pairs can be toggled and exported without retranslating', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en' }))
  })
  const sample = readFileSync(join(testRoot, 'short-reading.epub'))
  const files = ['short-reading.epub', 'short-reading_bilingual.epub'].map(name => join(testRoot, 'books', name))
  for (const file of files) writeFileSync(file, sample)
  try {
    await page.goto('/next/library')
    await page.getByRole('button', { name: 'Rebuild index' }).click()
    await page.getByRole('searchbox').fill('short-reading')
    await page.getByRole('link', { name: /short.reading/i }).first().click()
    const toggle = page.getByRole('checkbox', { name: /Short pairs/ })
    await expect(toggle).toBeChecked()
    await expect(page.getByText(/Additional pairs in this chapter · 1/)).toBeVisible()
    await toggle.uncheck()
    await expect(page.getByText(/Additional pairs in this chapter · 1/)).toHaveCount(0)
    await toggle.check()
    await expect(page.getByText(/Additional pairs in this chapter · 1/)).toBeVisible()
    await expectNoHorizontalOverflow(page)
    const event = page.waitForEvent('download')
    await page.getByRole('button', { name: 'Export study EPUB' }).click()
    expect((await event).suggestedFilename()).toBe('short-reading_bilingual_ja-short.epub')
    expect(readFileSync(files[1]!)).toEqual(sample)
  } finally {
    for (const file of files) rmSync(file, { force: true })
  }
})
