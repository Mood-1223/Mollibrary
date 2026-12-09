// @vitest-environment happy-dom
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { h } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import Review from '../src/components/VisionDocumentReview.vue'
import { documentApi, type VisionPages } from '../src/api/documents'
import { i18n } from '../src/i18n'

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('keeps an unsaved draft when navigation is cancelled, then moves after confirmation', async () => {
  const listing: VisionPages = {
    enabled: true, selected: [1, 2], rows: [{ page_number: 2, split_part: 0, status: 'needs_review' }],
  }
  vi.spyOn(documentApi, 'visionPages').mockImplementation(async (_, page) => page
    ? { ...listing, rows: [{ page_number: page, split_part: 0, status: 'done', raw_markdown: `Page ${page}` }] }
    : listing)
  vi.spyOn(documentApi, 'status').mockResolvedValue({ state: 'completed' } as Awaited<ReturnType<typeof documentApi.status>>)
  const confirm = vi.fn(() => false)
  vi.stubGlobal('confirm', confirm)
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/review', component: { render: () => h(Review, { docId: 'doc', initial: listing, canCalibre: false }) } },
    { path: '/other', component: { render: () => h('p', 'Other page') } },
  ] })
  await router.push('/review')
  const wrapper = mount(RouterView, { global: { plugins: [router, i18n] } })
  try {
    await flushPromises()
    const draft = () => wrapper.get('textarea').element.value
    await wrapper.get('textarea').setValue('Unsaved draft')
    await wrapper.get('button[aria-keyshortcuts="Alt+ArrowRight"]').trigger('click')
    expect(draft()).toBe('Unsaved draft')
    await router.push('/other')
    expect(router.currentRoute.value.path).toBe('/review')
    expect(wrapper.findAll('input[type="checkbox"]').slice(-2).every((box) => box.attributes('disabled') !== undefined)).toBe(true)
    confirm.mockReturnValue(true)
    await wrapper.get('button[aria-keyshortcuts="Alt+ArrowRight"]').trigger('click')
    await flushPromises()
    expect(draft()).toBe('Page 2')
  } finally {
    wrapper.unmount()
  }
})
