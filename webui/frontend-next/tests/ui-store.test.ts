import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useUiStore } from '../src/stores/ui'

describe('ui store visual effects', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    document.documentElement.className = ''
    delete document.documentElement.dataset.effect
  })

  it('toggles effects on and off while syncing html classes', () => {
    const ui = useUiStore()
    ui.init()
    expect(ui.effect).toBe('on')
    expect(document.documentElement.classList.contains('effects-on')).toBe(true)
    expect(document.documentElement.dataset.effect).toBe('on')

    ui.toggleEffect()
    expect(ui.effect).toBe('off')
    expect(document.documentElement.classList.contains('effects-on')).toBe(false)
    expect(document.documentElement.dataset.effect).toBe('off')

    ui.toggleEffect()
    expect(ui.effect).toBe('on')
    expect(document.documentElement.classList.contains('effects-on')).toBe(true)
  })

  it('migrates legacy named effect settings to on and preserves off', () => {
    localStorage.setItem('mollibrary.ui.v1', JSON.stringify({ effect: 'acg', theme: 'dark' }))
    const first = useUiStore()
    first.init()
    expect(first.effect).toBe('on')
    expect(first.theme).toBe('dark')
    expect(document.documentElement.classList.contains('effects-on')).toBe(true)

    first.setEffect('off')
    setActivePinia(createPinia())
    document.documentElement.className = ''
    const restored = useUiStore()
    restored.init()
    expect(restored.effect).toBe('off')
    expect(document.documentElement.classList.contains('effects-on')).toBe(false)
  })
})
