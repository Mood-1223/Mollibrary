import { afterEach, describe, expect, it, vi } from 'vitest'
import { downloadTextFile } from '../src/lib/log-download'

describe('downloadTextFile', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('downloads a text blob using the requested filename and releases its URL after the click', async () => {
    vi.useFakeTimers()
    const createObjectURL = vi.fn((_blob: Blob) => 'blob:test-logs')
    const revokeObjectURL = vi.fn()
    vi.stubGlobal('URL', { createObjectURL, revokeObjectURL })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    downloadTextFile('first filtered line\nsecond filtered line', 'mollibrary-server-logs.txt')

    expect(createObjectURL).toHaveBeenCalledOnce()
    const blob = createObjectURL.mock.calls[0][0] as Blob
    expect(blob.type).toBe('text/plain;charset=utf-8')
    expect(await blob.text()).toBe('first filtered line\nsecond filtered line')
    expect(click).toHaveBeenCalledOnce()
    expect(document.querySelector('a[download="mollibrary-server-logs.txt"]')).toBeNull()
    expect(revokeObjectURL).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(1000)
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:test-logs')
  })
})
