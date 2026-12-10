import { expect, test } from '@playwright/test'

test('finds the merge after reloading before the start response and labels a zero-translation result', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ locale: 'en', effect: 'off' }))
  })
  await page.route('**/api/books/merge/chapters?*', route => route.fulfill({
    json: { revision: 'test-edition', chapters: [{ id: 'first', title: 'Chapter One', count: 3 }] },
  }))
  await page.route('**/api/book-merge/auto/capabilities', route => route.fulfill({
    json: { embeddings: { e5: true, labse: false }, local_model: null },
  }))

  let releaseStart!: () => void
  const holdStart = new Promise<void>(resolve => { releaseStart = resolve })
  let statusLookups = 0
  let id: string
  await page.route('**/api/book-merge/auto/status?*', async route => {
    expect(new URL(route.request().url()).searchParams.get('job_id')).toBe(id)
    if (++statusLookups === 1) {
      await route.fulfill({ status: 404, json: { detail: 'Merge task not found.' } })
      return
    }
    await route.fulfill({ json: {
      job_id: id, status: 'completed', stage: 'completed', done: 1, total: 1,
      result: { path: 'Book One_bilingual_layout_fixture.epub', report: {
        source_blocks: 3, reused_blocks: 0, translated_blocks: 0, original_only_blocks: 3,
        verified_blocks: 0, repaired_blocks: 0, seconds: 1, manual_interventions: 0,
        issues: { unmatched_chapters: 1 }, unit_origins: { original_only: 3 },
      } },
    } })
  })
  await page.route('**/api/book-merge/auto/start', async route => {
    await holdStart
    await route.abort().catch(() => {})
  })

  await page.goto('/next/library/merge')
  const books = page.locator('select')
  await books.nth(0).selectOption('Book One.epub')
  await books.nth(1).selectOption('Book Two.epub')
  const start = page.waitForRequest('**/api/book-merge/auto/start')
  await page.getByRole('button', { name: 'Start automatic merge' }).click()
  id = (await start).postDataJSON().job_id
  expect(id).toMatch(/^[a-f0-9]{32}$/)
  try {
    await page.reload({ waitUntil: 'domcontentloaded' })
    await expect(page.getByRole('link', { name: 'Download quality report' })).toBeVisible()
    await expect(page.getByRole('link', { name: /download.*original/i })).toBeVisible()
    await expect(page.getByText(/no bilingual content/i)).toBeVisible()
    await expect(page.getByText(/^merge finished in [\d.]+ s\.$/i)).toHaveCount(0)
    await expect(page.locator('a[href*="/layout?source="]')).toHaveCount(0)
    expect(statusLookups).toBeGreaterThanOrEqual(2)
    await page.evaluate(value => localStorage.setItem('mollibrary.auto-merge.job', value), id)
    await page.reload()
    await expect(page.getByRole('link', { name: 'Download quality report' })).toBeVisible()
  } finally {
    releaseStart()
  }
})

test('mobile navigation contains focus and returns it when dismissed', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ locale: 'en', effect: 'off' }))
  })
  await page.goto('/next/')
  const open = page.getByRole('button', { name: 'Open navigation menu' })
  await open.focus()
  await page.keyboard.press('Enter')
  const drawer = page.getByRole('dialog')
  await expect(drawer).toBeVisible()
  for (const key of ['Tab', 'Shift+Tab', 'Shift+Tab']) {
    await expect.poll(() => drawer.evaluate(el => el.contains(document.activeElement))).toBe(true)
    await page.keyboard.press(key)
  }
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  await expect(open).toBeFocused()
  await open.click()
  await drawer.getByRole('link', { name: 'Library', exact: true }).click()
  await expect(page).toHaveURL(/\/next\/library$/)
  await expect(drawer).toBeHidden()
})

test('saved dark theme is applied before the application script loads', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ locale: 'en', theme: 'dark', effect: 'off' }))
  })
  let loadApp!: () => void
  const gate = new Promise<void>(resolve => { loadApp = resolve })
  await page.route('**/next/assets/index-*.js', async route => {
    await gate
    await route.continue()
  })
  try {
    await page.goto('/next/', { waitUntil: 'commit' })
    await expect(page.locator('html')).toHaveClass(/(^|\s)dark(\s|$)/)
    await expect(page.locator('html')).toHaveCSS('background-color', 'rgb(0, 0, 0)')
    await expect(page.locator('main')).toHaveCount(0)
  } finally {
    loadApp()
  }
  await expect(page.locator('main')).toBeVisible()
})

test('changing reduced motion stops the background canvas without reloading', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await page.addInitScript(() => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ locale: 'en', effect: 'on' }))
    const audit = globalThis as typeof globalThis & { auditDraws: number }
    audit.auditDraws = 0
    const clearRect = CanvasRenderingContext2D.prototype.clearRect
    CanvasRenderingContext2D.prototype.clearRect = function (x, y, w, h) {
      if (this.canvas.parentElement?.classList.contains('overflow-hidden')) {
        audit.auditDraws += 1
      }
      clearRect.call(this, x, y, w, h)
    }
  })
  await page.goto('/next/')
  const draws = () => page.evaluate(() => (globalThis as typeof globalThis & { auditDraws: number }).auditDraws)
  await expect.poll(draws).toBeGreaterThan(3)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  // Let the browser deliver the media-query change and the final canvas clear.
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
  const stopped = await draws()
  await page.waitForTimeout(300)
  expect(await draws()).toBe(stopped)
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await expect.poll(draws).toBeGreaterThan(stopped + 3)
})
