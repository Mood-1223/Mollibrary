import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useUiStore } from '../src/stores/ui'

describe('ui store ambient effects', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    document.documentElement.className = ''
    delete document.documentElement.dataset.effect
  })

  it('cycles through antigravity, snow, acg, and off while syncing html classes', () => {
    const ui = useUiStore()
    ui.init()
    expect(ui.effect).toBe('antigravity')
    expect(document.documentElement.classList.contains('effect-acg')).toBe(false)
    expect(document.documentElement.dataset.effect).toBe('antigravity')

    ui.cycleEffect()
    expect(ui.effect).toBe('snow')
    expect(document.documentElement.classList.contains('effect-acg')).toBe(false)

    ui.cycleEffect()
    expect(ui.effect).toBe('acg')
    expect(document.documentElement.classList.contains('effect-acg')).toBe(true)
    expect(document.documentElement.dataset.effect).toBe('acg')

    ui.cycleEffect()
    expect(ui.effect).toBe('off')
    expect(document.documentElement.classList.contains('effect-acg')).toBe(false)

    ui.cycleEffect()
    expect(ui.effect).toBe('antigravity')
  })

  it('persists and restores the acg effect across reloads', () => {
    const first = useUiStore()
    first.init()
    first.setEffect('acg')

    setActivePinia(createPinia())
    document.documentElement.className = ''
    const restored = useUiStore()
    restored.init()
    expect(restored.effect).toBe('acg')
    expect(document.documentElement.classList.contains('effect-acg')).toBe(true)
    expect(document.documentElement.dataset.effect).toBe('acg')
  })
})
