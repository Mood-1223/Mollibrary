import { expect, test, type Page } from '@playwright/test'

const BOOK_NAME = 'browser-flow_bilingual.epub'

type StartBody = Record<string, unknown>

const idleStatus = {
  state: 'idle', pid: null, book: null, resume_used: false, started_at: null, finished_at: null,
  done: 0, total: null, pct: null, rate: null, speed: null, eta: null, exit_code: null,
  started_by_scheduler: false, run_id: null, error_summary: null, cause: null, log_path: null,
}

const mockJson = (body: unknown) => ({
  status: 200,
  contentType: 'application/json',
  body: JSON.stringify(body),
})

async function setLocale(page: Page, locale: string): Promise<void> {
  await page.evaluate((value) => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: value }))
  }, locale)
}

test('chapter range applies to full runs and quick trials in the translation studio', async ({ page }) => {
  test.setTimeout(120_000)

  const startBodies: StartBody[] = []
  // 拦截任务启动：请求体由前端组装后在此断言，后端从不真正开跑，也绝不触达模型。
  await page.route('**/api/task/start', async (route) => {
    startBodies.push(route.request().postDataJSON() as StartBody)
    await route.fulfill(mockJson(idleStatus))
  })
  // 双章节合成书按 _bilingual 命名，生产 /api/books 把它视为成品而隐藏；
  // 这里只在书单层暴露它，/api/books/toc 仍走真实端点解析真实章节。
  await page.route('**/api/books/progress?*', route => route.fulfill(mockJson({
    revision: 'synthetic', active: false, count: 0, settings: {}, has_output: false,
  })))
  await page.route('**/api/books', (route) => route.fulfill(mockJson([
    {
      name: BOOK_NAME, type: 'epub', size: 2000, mtime: 1, has_bilingual: true,
      has_temp: false, has_preview: false, bin_done: null, bin_corrupted: false,
      bin_error: null, terms_count: 0,
    },
  ])))
  await page.addInitScript(() => {
    class IdleEventSource {
      onopen: (() => void) | null = null
      onerror: (() => void) | null = null
      addEventListener(): void {}
      close(): void {}
    }
    Object.defineProperty(window, 'EventSource', { configurable: true, value: IdleEventSource })
  })

  await page.goto('/next/translate')
  await setLocale(page, 'en')
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Translation Studio', level: 2 })).toBeVisible()

  const startButton = page.getByRole('button', { name: 'Start translation' })
  const trialBox = page.getByRole('checkbox', { name: 'Quick trial' })
  const paragraphsInput = page.getByLabel('Translate at most the first N paragraphs')
  const previewHint = page.getByText(
    'Trials produce a separate preview EPUB; it appears in the outputs section below once the task finishes.',
  )

  await page.getByLabel('Source book').selectOption(BOOK_NAME)
  const chapterPicker = page.getByLabel('Chapters (multi-select)')
  await expect(chapterPicker).toBeVisible()
  await expect(chapterPicker.locator('option')).toHaveText([
    'Chapter One', 'Chapter Two', 'Browser Upload Sample',
  ])
  await expect(page.getByText(
    'Leave chapters unselected to translate the whole book; selecting chapters processes only those files.',
  )).toBeVisible()
  await expect(page.getByText('Quick trials additionally apply the paragraph limit.')).toBeVisible()
  await expect(paragraphsInput).toHaveCount(0)
  await expect(previewHint).toHaveCount(0)

  // (a) 正式模式选中 Chapter One：test=false，only_filelist 指向该章 XHTML。
  await chapterPicker.selectOption('chapter.xhtml')
  await startButton.click()
  await expect.poll(() => startBodies.length).toBe(1)
  expect(startBodies[0]).toMatchObject({ book: BOOK_NAME, test: false, only_filelist: 'chapter.xhtml' })

  // 全选同样视为全书。
  await chapterPicker.selectOption(['chapter.xhtml', 'chapter-two.xhtml', 'nav.xhtml'])
  await startButton.click()
  await expect.poll(() => startBodies.length).toBe(2)
  expect(startBodies[1]).toMatchObject({ test: false, only_filelist: '' })

  // (b) 正式模式不选章节：only_filelist 为空 = 整本书。
  await chapterPicker.selectOption([])
  await startButton.click()
  await expect.poll(() => startBodies.length).toBe(3)
  expect(startBodies[2]).toMatchObject({ book: BOOK_NAME, test: false, only_filelist: '' })

  // 切换快速试译不清空已选章节；试译段落数与独立产物提示仍只在试译模式出现。
  await chapterPicker.selectOption('chapter-two.xhtml')
  await trialBox.check()
  await expect(chapterPicker).toHaveValues(['chapter-two.xhtml'])
  await expect(paragraphsInput).toBeVisible()
  await expect(previewHint).toBeVisible()

  // (c) 试译模式选中章节：test=true、test_num=设置值、only_filelist 仍是选中文件。
  await paragraphsInput.fill('5')
  await startButton.click()
  await expect.poll(() => startBodies.length).toBe(4)
  expect(startBodies[3]).toMatchObject({
    book: BOOK_NAME, test: true, test_num: 5, only_filelist: 'chapter-two.xhtml',
  })

  // 简体中文标签/提示可见，行为一致。
  await setLocale(page, 'zh-CN')
  await page.reload()
  await expect(page.getByRole('heading', { name: '翻译工作台', level: 2 })).toBeVisible()
  await page.getByLabel('源书').selectOption(BOOK_NAME)
  const zhChapters = page.getByLabel('章节（可多选）')
  await expect(zhChapters).toBeVisible()
  await expect(zhChapters.locator('option')).toHaveText([
    'Chapter One', 'Chapter Two', 'Browser Upload Sample',
  ])
  await expect(page.getByText('不选择章节即翻译整本书；选择章节后仅处理所选文件。')).toBeVisible()
  const zhTrialBox = page.getByRole('checkbox', { name: '快速试译' })
  await zhTrialBox.check()
  await expect(page.getByText('快速试译还会应用段落数上限。')).toBeVisible()
  await expect(page.getByText('试译产出独立的预览成品，任务结束后会显示在下方成品区域。')).toBeVisible()
  await zhChapters.selectOption('chapter.xhtml')
  await page.getByLabel('最多翻译前 N 段').fill('3')
  await page.getByRole('button', { name: '开始翻译' }).click()
  await expect.poll(() => startBodies.length).toBe(5)
  expect(startBodies[4]).toMatchObject({
    book: BOOK_NAME, test: true, test_num: 3, only_filelist: 'chapter.xhtml',
  })

  // TOC 读取失败：正式与试译两种模式都能看到错误提示。
  await page.route('**/api/books/toc*', (route) => route.fulfill({
    status: 500,
    contentType: 'application/json',
    body: JSON.stringify({ detail: 'synthetic toc failure' }),
  }))
  await page.reload()
  await page.getByLabel('源书').selectOption(BOOK_NAME)
  const tocError = page.getByText('无法读取 EPUB 目录')
  await expect(tocError).toBeVisible()
  // 重载后试译默认回到正式模式；这里真正切到快速试译，验证错误提示与模式无关，
  // 章节选择器因目录缺失而隐藏，试译专属提示照常出现。
  await zhTrialBox.check()
  await expect(page.getByText('试译产出独立的预览成品，任务结束后会显示在下方成品区域。')).toBeVisible()
  await expect(tocError).toBeVisible()
  await expect(page.getByLabel('章节（可多选）')).toHaveCount(0)
})

test('finished outputs appear in the studio and the layout link preselects the file', async ({ page }) => {
  test.setTimeout(120_000)

  await page.route('**/api/books/progress?*', route => route.fulfill(mockJson({
    revision: 'synthetic', active: false, count: 0, settings: {}, has_output: false,
  })))
  await page.route('**/api/books', (route) => route.fulfill(mockJson([
    {
      name: BOOK_NAME, type: 'epub', size: 2000, mtime: 1, has_bilingual: true,
      has_temp: false, has_preview: false, bin_done: null, bin_corrupted: false,
      bin_error: null, terms_count: 0,
    },
  ])))
  // 成品列表同样走拦截：假成品名不会存在于真实书库，/api/download 未被拦截即 404，
  // 本用例只断言界面呈现与跳转预选，不验证阅读器内容。
  // 两个成品里被链接指向的不是第一个：默认回退会选中第一项，只有 ?source= 生效才选中它。
  await page.route('**/api/outputs', (route) => route.fulfill(mockJson([
    {
      name: 'browser-flow_bilingual.epub', size: 8192, mtime: 1_700_000_100,
      temp: false, preview: false, layout: false, locale: null, book: BOOK_NAME, format: 'epub',
      canonical: true, run_id: null,
    },
    {
      name: 'browser-flow_bilingual_preview.epub', size: 4096, mtime: 1_700_000_000,
      temp: false, preview: true, layout: false, locale: null, book: BOOK_NAME, format: 'epub',
      canonical: false, run_id: null,
    },
  ])))
  await page.addInitScript(() => {
    class IdleEventSource {
      onopen: (() => void) | null = null
      onerror: (() => void) | null = null
      addEventListener(): void {}
      close(): void {}
    }
    Object.defineProperty(window, 'EventSource', { configurable: true, value: IdleEventSource })
  })

  await page.goto('/next/translate')
  await setLocale(page, 'en')
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Translation Studio', level: 2 })).toBeVisible()
  await page.getByLabel('Source book').selectOption(BOOK_NAME)

  await expect(page.getByText('Translation outputs')).toBeVisible()
  await expect(page.getByText('browser-flow_bilingual_preview.epub')).toBeVisible()
  await expect(page.getByText('Trial preview')).toBeVisible()
  await expect(
    page.locator('a[href="/api/download?name=browser-flow_bilingual_preview.epub"]'),
  ).toBeVisible()

  const layoutLink = page.locator('a[href="/next/layout?source=browser-flow_bilingual_preview.epub"]')
  await expect(layoutLink).toBeVisible()
  await layoutLink.click()
  await expect(page).toHaveURL(/\/next\/layout/)

  // 排版工作台的导出源与阅读器文件都按 ?source= 预选。
  await expect(page.getByLabel('Bilingual EPUB source')).toHaveValue(
    'browser-flow_bilingual_preview.epub',
  )
  await expect.poll(() => page.evaluate(() =>
    Array.from(document.querySelectorAll('select')).some(
      (select) => (select as HTMLSelectElement).value === 'browser-flow_bilingual_preview.epub',
    ),
  )).toBe(true)
})

test('reviews a local glossary draft, keeps edits and enables matching terms for the next task', async ({ page }) => {
  const name = 'Book One.epub'
  const requests: StartBody[] = []
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en', effect: 'off' }))
  })
  await page.route('**/api/config', route => route.fulfill(mockJson({ model_source: 'local', language: 'zh-hans' })))
  await page.route('**/api/local-model/health*', route => route.fulfill(mockJson({
    available: true, healthy: true, model_name: 'test-model', models: ['test-model'],
  })))
  await page.route('**/api/books/terms/suggest', route => {
    expect(route.request().postDataJSON()).toEqual({ name, language: 'zh-hans', only_filelist: '', translate_tags: 'p' })
    return route.fulfill(mockJson({ sample_chars: 48, terms: [
      { src: 'Moonlight Archive', dst: '月光档案馆', count: 2 }, { src: 'Orin', dst: '奥林', count: 1 },
    ] }))
  })
  await page.route('**/api/task/start', route => {
    requests.push(route.request().postDataJSON() as StartBody)
    return route.fulfill(mockJson(idleStatus))
  })
  await page.goto('/next/translate?book=' + encodeURIComponent(name))
  const dialog = page.getByRole('dialog')
  const generate = page.getByRole('button', { name: 'Generate locally', exact: true })
  await generate.click()
  await expect(dialog.getByText(/Found 2 new/)).toBeVisible()
  const getTerms = async () => (await page.request.get('/api/books/terms', { params: { name } })).json()
  expect((await getTerms()).terms).toEqual([])
  const search = dialog.getByRole('searchbox')
  await search.fill('档案馆')
  const translation = dialog.getByRole('textbox', { name: 'Translation', exact: true })
  await dialog.getByRole('checkbox', { name: /Japanese reading aids/ }).check()
  await dialog.getByRole('textbox', { name: /Hiragana or original spelling/ }).fill('ムーン')
  await translation.fill('月下文库')
  await expect(translation).toHaveValue('月下文库')
  await search.clear()
  await dialog.getByRole('button', { name: 'Remove Orin' }).click()
  try {
    await dialog.getByRole('button', { name: 'Save and enable (1)' }).click()
    await expect(dialog).toHaveCount(0)
    expect((await getTerms()).terms).toEqual([{ src: 'Moonlight Archive', dst: '月下文库', reading: 'むーん', count: 2 }])
    const enabled = page.getByRole('checkbox', { name: /glossary/ })
    await expect(enabled).toBeChecked()
    await page.getByRole('combobox', { name: 'Target language', exact: true }).selectOption('ja')
    await expect(enabled).toBeDisabled()
    await expect(enabled).not.toBeChecked()
    await page.getByRole('combobox', { name: 'Target language', exact: true }).selectOption('zh-hans')
    await page.getByLabel('Source book').selectOption('Book Two.epub')
    await expect(enabled).not.toBeChecked()
    await page.getByLabel('Source book').selectOption(name)
    await expect(enabled).toBeChecked()
    await page.setViewportSize({ width: 390, height: 844 })
    await generate.click()
    await expect(dialog.getByText(/Found 1 new/)).toBeVisible()
    await expect(dialog.getByRole('textbox', { name: 'Translation', exact: true }).last()).toHaveValue('月下文库')
    expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toHaveCount(0)
    expect((await getTerms()).count).toBe(1)
    await page.getByRole('button', { name: 'Start translation' }).click()
    await expect.poll(() => requests.length).toBe(1)
    expect(requests[0]).toMatchObject({ book: name, glossary: true, glossary_refresh: false, model_source: 'local' })
  } finally {
    const cleanup = await page.request.delete('/api/books/terms', { params: { name } })
    expect(cleanup.ok()).toBeTruthy()
  }
})

test('restores a chapter checkpoint and requires confirmation to restart', async ({ page }) => {
  const sent: StartBody[] = []
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ theme: 'light', locale: 'en', effect: 'off' }))
  })
  await page.route('**/api/config', route => route.fulfill(mockJson({
    model_source: 'cloud', language: 'ja', max_segment_chars: 640,
  })))
  await page.route('**/api/books/progress?*', route => route.fulfill(mockJson({
    revision: 'checkpoint-v1', active: true, count: 27, has_output: false, has_temp: true,
    settings: { language: 'zh-hans', source_language: 'en', max_segment_chars: 160,
      only_filelist: 'chapter.xhtml', translation_profile: 'inst_trans', use_context: true },
  })))
  await page.route('**/api/task/start', route => {
    sent.push(route.request().postDataJSON())
    return route.fulfill(mockJson(idleStatus))
  })
  await page.goto('/next/translate?book=Book%20One.epub')
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await expect(page.getByText('Saved progress · 27 paragraphs')).toBeVisible()
  await expect(page.getByRole('listbox')).toHaveValues(['chapter.xhtml'])
  await button('320').click()
  await expect(button('Continue translation')).toBeDisabled()
  await expect(page.getByRole('alert')).toContainText('Segment length')
  await button('Restore settings').click()
  await button('Continue translation').click()
  await expect.poll(() => sent.length).toBe(1)
  expect(sent[0]).toMatchObject({ language: 'zh-hans', source_language: 'en', max_segment_chars: 160,
    only_filelist: 'chapter.xhtml', translation_profile: 'inst_trans', use_context: true,
    resume: null, progress_revision: 'checkpoint-v1' })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('combobox', { name: 'Resume behavior' }).selectOption('fresh')
  await button('Restart translation').click()
  await expect(page.getByRole('dialog')).toContainText('Version history')
  await button('Cancel').click()
  expect(sent).toHaveLength(1)
  await button('Restart translation').click()
  await button('Back up and restart').click()
  await expect.poll(() => sent.length).toBe(2)
  expect(sent[1]).toMatchObject({ resume: false, restart: true, progress_revision: 'checkpoint-v1' })
})
