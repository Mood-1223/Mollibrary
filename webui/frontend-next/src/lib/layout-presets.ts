export type LayoutFontFamily = 'original' | 'serif' | 'sans' | 'noto-sans-sc' | 'noto-serif-sc'
export type LayoutAlignment = 'left' | 'justify'
export type LayoutReadingOrder = 'source-first' | 'translation-first' | 'translation-only' | 'source-only'

export interface TextLayoutSettings {
  fontFamily: LayoutFontFamily
  fontSize: number
  fontWeight: 'normal' | 'bold'
  inkGray: number
  lineHeight: number
  paragraphGap: number
  alignment: LayoutAlignment
  indent: boolean
}

export interface LayoutSettings {
  source: TextLayoutSettings
  translation: TextLayoutSettings
  pageMargin: number
  readingOrder: LayoutReadingOrder
  /** 导出时可选：把所选内置 Noto 字体整包写入新 EPUB（不影响来源文件）。 */
  embedFonts?: boolean
}

export interface LayoutPreset {
  id: string
  name: string
  immutable: boolean
  settings: LayoutSettings
}

export const ORIGINAL_DEFAULT_ID = 'original-default'
export const LAYOUT_PRESETS_STORAGE_KEY = 'mollibrary.layout-presets.v1'

export const ORIGINAL_DEFAULT_PRESET: Readonly<LayoutPreset> = Object.freeze({
  id: ORIGINAL_DEFAULT_ID,
  name: '',
  immutable: true,
  settings: Object.freeze({
    source: Object.freeze({
      fontFamily: 'original', fontSize: 16, fontWeight: 'normal', inkGray: 38,
      lineHeight: 1.6, paragraphGap: 12, alignment: 'left', indent: false,
    }),
    translation: Object.freeze({
      fontFamily: 'original', fontSize: 16, fontWeight: 'normal', inkGray: 54,
      lineHeight: 1.6, paragraphGap: 16, alignment: 'left', indent: false,
    }),
    pageMargin: 32,
    readingOrder: 'source-first',
    embedFonts: false,
  }),
}) as Readonly<LayoutPreset>

const FONT_FAMILIES = new Set<LayoutFontFamily>([
  'original', 'serif', 'sans', 'noto-sans-sc', 'noto-serif-sc',
])
const ALIGNMENTS = new Set<LayoutAlignment>(['left', 'justify'])
const READING_ORDERS = new Set<LayoutReadingOrder>([
  'source-first', 'translation-first', 'translation-only', 'source-only',
])

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function numberIn(value: unknown, fallback: number, min: number, max: number): number {
  const parsed = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(parsed) ? Math.min(max, Math.max(min, parsed)) : fallback
}

function normalizeText(value: unknown, fallback: TextLayoutSettings): TextLayoutSettings | null {
  const input = record(value)
  if (!input) return null
  const family = input.fontFamily as LayoutFontFamily
  const alignment = input.alignment as LayoutAlignment
  return {
    fontFamily: FONT_FAMILIES.has(family) ? family : fallback.fontFamily,
    fontSize: numberIn(input.fontSize, fallback.fontSize, 12, 28),
    fontWeight: input.fontWeight === 'bold' ? 'bold' : 'normal',
    inkGray: numberIn(input.inkGray, fallback.inkGray, 0, 180),
    lineHeight: numberIn(input.lineHeight, fallback.lineHeight, 1.2, 2.2),
    paragraphGap: numberIn(input.paragraphGap, fallback.paragraphGap, 0, 32),
    alignment: ALIGNMENTS.has(alignment) ? alignment : fallback.alignment,
    indent: Boolean(input.indent),
  }
}

export function cloneLayoutSettings(settings: LayoutSettings): LayoutSettings {
  return {
    source: { ...settings.source },
    translation: { ...settings.translation },
    pageMargin: settings.pageMargin,
    readingOrder: settings.readingOrder,
    embedFonts: settings.embedFonts ?? false,
  }
}

export function normalizeLayoutSettings(value: unknown): LayoutSettings | null {
  const input = record(value)
  if (!input) return null
  const source = normalizeText(input.source, ORIGINAL_DEFAULT_PRESET.settings.source)
  const translation = normalizeText(input.translation, ORIGINAL_DEFAULT_PRESET.settings.translation)
  const readingOrder = input.readingOrder as LayoutReadingOrder
  if (!source || !translation) return null
  return {
    source,
    translation,
    pageMargin: numberIn(input.pageMargin, ORIGINAL_DEFAULT_PRESET.settings.pageMargin, 16, 80),
    readingOrder: READING_ORDERS.has(readingOrder) ? readingOrder : 'source-first',
    embedFonts: Boolean(input.embedFonts),
  }
}

export function loadLayoutPresets(storage: Storage = window.localStorage): LayoutPreset[] {
  const defaults: LayoutPreset[] = [{
    ...ORIGINAL_DEFAULT_PRESET,
    settings: cloneLayoutSettings(ORIGINAL_DEFAULT_PRESET.settings),
  }]
  try {
    const raw = storage.getItem(LAYOUT_PRESETS_STORAGE_KEY)
    if (!raw) return defaults
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return defaults
    const saved = parsed.flatMap((value): LayoutPreset[] => {
      const input = record(value)
      const settings = normalizeLayoutSettings(input?.settings)
      if (!input || !settings || typeof input.id !== 'string' || !input.id
        || input.id === ORIGINAL_DEFAULT_ID || typeof input.name !== 'string' || !input.name.trim()) {
        return []
      }
      return [{ id: input.id, name: input.name.trim().slice(0, 60), immutable: false, settings }]
    })
    return [...defaults, ...saved]
  } catch {
    return defaults
  }
}

export function saveLayoutPresets(presets: LayoutPreset[], storage: Storage = window.localStorage): void {
  const custom = presets
    .filter((preset) => !preset.immutable && preset.id !== ORIGINAL_DEFAULT_ID)
    .map((preset) => ({
      id: preset.id,
      name: preset.name.trim().slice(0, 60),
      settings: normalizeLayoutSettings(preset.settings),
    }))
    .filter((preset) => preset.name && preset.settings)
  storage.setItem(LAYOUT_PRESETS_STORAGE_KEY, JSON.stringify(custom))
}

export function createLayoutPreset(name: string, settings: LayoutSettings): LayoutPreset {
  const suffix = Math.random().toString(36).slice(2, 9)
  return {
    id: `layout-${Date.now()}-${suffix}`,
    name: name.trim().slice(0, 60),
    immutable: false,
    settings: cloneLayoutSettings(settings),
  }
}
