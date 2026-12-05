import { describe, expect, it } from 'vitest'
import {
  createLayoutPreset,
  LAYOUT_PRESETS_STORAGE_KEY,
  loadLayoutPresets,
  ORIGINAL_DEFAULT_ID,
  ORIGINAL_DEFAULT_PRESET,
  saveLayoutPresets,
} from '../src/lib/layout-presets'

class MemoryStorage implements Storage {
  private values = new Map<string, string>()

  get length(): number { return this.values.size }
  clear(): void { this.values.clear() }
  getItem(key: string): string | null { return this.values.get(key) ?? null }
  key(index: number): string | null { return [...this.values.keys()][index] ?? null }
  removeItem(key: string): void { this.values.delete(key) }
  setItem(key: string, value: string): void { this.values.set(key, value) }
}

describe('layout presets', () => {
  it('always supplies an immutable original default when storage is empty', () => {
    const presets = loadLayoutPresets(new MemoryStorage())
    expect(presets).toHaveLength(1)
    expect(presets[0]).toMatchObject({ id: ORIGINAL_DEFAULT_ID, immutable: true })
  })

  it('round trips personal presets without allowing a stored default to replace the original', () => {
    const storage = new MemoryStorage()
    const original = createLayoutPreset('Reading room', ORIGINAL_DEFAULT_PRESET.settings)
    saveLayoutPresets([
      { ...ORIGINAL_DEFAULT_PRESET, name: 'Changed default' },
      { ...original, settings: { ...original.settings, pageMargin: 48 } },
    ], storage)

    const loaded = loadLayoutPresets(storage)
    expect(loaded).toHaveLength(2)
    expect(loaded[0]).toMatchObject({ id: ORIGINAL_DEFAULT_ID, immutable: true, name: '' })
    expect(loaded[1]).toMatchObject({ id: original.id, name: 'Reading room', immutable: false })
    expect(loaded[1]!.settings.pageMargin).toBe(48)
    expect(storage.getItem(LAYOUT_PRESETS_STORAGE_KEY)).not.toContain('Changed default')
  })

  it('ignores malformed saved preset data', () => {
    const storage = new MemoryStorage()
    storage.setItem(LAYOUT_PRESETS_STORAGE_KEY, '{bad json')
    expect(loadLayoutPresets(storage)).toHaveLength(1)
  })
})
