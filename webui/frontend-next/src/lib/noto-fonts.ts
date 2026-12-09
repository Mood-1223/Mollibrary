import type { LayoutFontFamily, LayoutSettings } from './layout-presets'

export interface NotoFontAsset {
  value: LayoutFontFamily
  family: string
  postscript: string
  bundledFile: string
  bytes: number
  genericFallback: 'sans-serif' | 'serif'
}

/** 与 public/fonts/ 下逐字节一致的完整静态 OpenType Collection（未子集化）。
 * 字节序号必须与真实文件一致，导出体积提示据此显示。 */
export const NOTO_FONT_ASSETS: readonly NotoFontAsset[] = [
  {
    value: 'noto-sans-sc',
    family: 'Noto Sans CJK SC',
    postscript: 'NotoSansCJKsc-Regular',
    bundledFile: 'NotoSansCJK-Regular.ttc',
    bytes: 19484784,
    genericFallback: 'sans-serif',
  },
  {
    value: 'noto-serif-sc',
    family: 'Noto Serif CJK SC',
    postscript: 'NotoSerifCJKsc-Regular',
    bundledFile: 'NotoSerifCJK-Regular.ttc',
    bytes: 26286892,
    genericFallback: 'serif',
  },
]

const ASSET_BY_VALUE = new Map(NOTO_FONT_ASSETS.map((asset) => [asset.value, asset]))

export function notoAsset(value: LayoutFontFamily): NotoFontAsset | null {
  return ASSET_BY_VALUE.get(value) ?? null
}

export function cssFontStack(value: LayoutFontFamily): string {
  if (value === 'serif') return 'Georgia, "Times New Roman", serif'
  if (value === 'sans') return 'Arial, Helvetica, sans-serif'
  if (value === 'original') return 'inherit'
  const asset = ASSET_BY_VALUE.get(value)
  return asset ? `"${asset.family}", ${asset.genericFallback}` : 'inherit'
}

export function selectedNotoAssets(
  settings: LayoutSettings | readonly LayoutSettings[],
): NotoFontAsset[] {
  const list = Array.isArray(settings) ? settings : [settings]
  const values = new Set<LayoutFontFamily>()
  for (const item of list) {
    if (!item?.source || !item?.translation) continue
    values.add(item.source.fontFamily)
    values.add(item.translation.fontFamily)
  }
  return [...values]
    .map(notoAsset)
    .filter((asset): asset is NotoFontAsset => asset !== null)
}

/** TTC 通过 URL 片段标识符（内嵌 PostScript 名）选择 SC 字面；
 * 不支持片段选择的引擎会退回集合首个字面（JP）或通用字体。 */
export function fontFaceRule(asset: NotoFontAsset, srcUrl: string): string {
  return `@font-face { font-family: "${asset.family}"; src: url("${srcUrl}#${asset.postscript}") format("collection"); }`
}

export function fontAssetUrl(asset: NotoFontAsset): string {
  return `${import.meta.env.BASE_URL}fonts/${asset.bundledFile}`
}

/** 应用页面（无 CSP 限制）直接用同源 URL 声明两个字面；@font-face 本身惰性加载，
 * 只有预览文本真正用到时才会拉取字体字节。 */
export function appFontFaceCss(): string {
  return NOTO_FONT_ASSETS.map((asset) => fontFaceRule(asset, fontAssetUrl(asset))).join('\n')
}

let appFontFaceInstalled = false

export function ensureAppFontFace(doc: Document = document): void {
  if (appFontFaceInstalled || doc.getElementById('mollibrary-noto-font-faces')) return
  const style = doc.createElement('style')
  style.id = 'mollibrary-noto-font-faces'
  style.textContent = appFontFaceCss()
  doc.head.appendChild(style)
  appFontFaceInstalled = true
}

function toFontDataUrl(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer)
  let binary = ''
  const chunk = 0x8000
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...bytes.subarray(index, index + chunk))
  }
  return `data:font/collection;base64,${btoa(binary)}`
}

const dataUrlCache = new Map<string, Promise<string>>()

/** epub.js iframe 文档的 CSP 只允许 data:/blob: 字体，因此按需把所选字面转成
 * data URL 后再声明 @font-face；同一字面全应用只取一次。 */
export function loadNotoFontFaceCss(values: Iterable<LayoutFontFamily>): Promise<string> {
  const assets = [...new Set(values)]
    .map(notoAsset)
    .filter((asset): asset is NotoFontAsset => asset !== null)
  const pending = assets.map(async (asset) => {
    let dataUrl = dataUrlCache.get(asset.value)
    if (!dataUrl) {
      dataUrl = fetch(fontAssetUrl(asset))
        .then(async (response) => {
          if (!response.ok) throw new Error(`font asset request failed: ${response.status}`)
          return toFontDataUrl(await response.arrayBuffer())
        })
      dataUrlCache.set(asset.value, dataUrl)
      void dataUrl.catch(() => dataUrlCache.delete(asset.value))
    }
    return fontFaceRule(asset, await dataUrl)
  })
  return Promise.all(pending).then((rules) => rules.join('\n'))
}

export function __resetNotoFontFaceCacheForTests(): void {
  dataUrlCache.clear()
}

export function formatFontBytes(bytes: number): string {
  const mib = bytes / (1024 * 1024)
  return `${mib.toFixed(mib >= 10 ? 1 : 2)} MiB`
}
