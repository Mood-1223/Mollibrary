import type { LayoutSettings } from './layout-presets'
import { cssFontStack } from './noto-fonts'

export interface EpubNavigationItem {
  href: string
  label: string
  subitems?: EpubNavigationItem[]
}

export interface ReaderChapter {
  id: string
  href: string
  label: string
  depth: number
}

export type ReaderPane = 'both' | 'source' | 'translation'

export const CURRENT_DRAFT_ID = 'current-workbench-draft'

export function flattenNavigation(items: EpubNavigationItem[]): ReaderChapter[] {
  const chapters: ReaderChapter[] = []
  const visit = (entries: EpubNavigationItem[], depth: number): void => {
    entries.forEach((entry) => {
      if (entry.href) {
        chapters.push({
          id: `${chapters.length}:${entry.href}`,
          href: entry.href,
          label: entry.label || entry.href,
          depth,
        })
      }
      if (entry.subitems?.length) visit(entry.subitems, depth + 1)
    })
  }
  visit(items, 0)
  return chapters
}

function textRules(value: LayoutSettings['source']): Record<string, string> {
  return {
    fontFamily: cssFontStack(value.fontFamily),
    fontSize: `${value.fontSize}px`,
    fontWeight: value.fontWeight,
    color: `rgb(${value.inkGray}, ${value.inkGray}, ${value.inkGray})`,
    lineHeight: String(value.lineHeight),
    textAlign: value.alignment,
    textIndent: value.indent ? '1.4em' : '0',
  }
}

export function readerTheme(
  settings: LayoutSettings,
  pane: ReaderPane = 'both',
): Record<string, Record<string, string>> {
  const rules: Record<string, Record<string, string>> = {
    body: { margin: `${settings.pageMargin}px !important` },
    '.bilingual-source': {
      ...textRules(settings.source),
      display: 'block',
      margin: `0 0 ${settings.source.paragraphGap}px`,
    },
    '.bilingual-translation': {
      ...textRules(settings.translation),
      display: 'block',
      margin: `0 0 ${settings.translation.paragraphGap}px`,
    },
    '.bilingual-source > p, .bilingual-translation > p': {
      margin: '0',
      padding: '0',
    },
  }

  if (pane === 'source' || (pane === 'both' && settings.readingOrder === 'source-only')) {
    rules['.bilingual-translation']!.display = 'none !important'
  } else if (pane === 'translation' || (pane === 'both' && settings.readingOrder === 'translation-only')) {
    rules['.bilingual-source']!.display = 'none !important'
  }
  return rules
}

const READER_FONT_STYLE_ID = 'mollibrary-reader-font-faces'

/** 在章节 iframe 文档内声明所选内置字面（data URL @font-face）；
 * css 为空串时移除已注入的声明。themes.default 的对象式规则保持不变。 */
export function ensureReaderFontFace(document: Document, css: string): void {
  const head = document.head
  if (!head) return
  const existing = head.querySelector(`style#${READER_FONT_STYLE_ID}`)
  if (!css) {
    existing?.remove()
    return
  }
  if (existing instanceof HTMLStyleElement) {
    existing.textContent = css
    return
  }
  const style = document.createElement('style')
  style.id = READER_FONT_STYLE_ID
  style.textContent = css
  head.appendChild(style)
}

const READER_CSP = [
  "default-src 'none'",
  "script-src 'none'",
  "connect-src 'none'",
  "object-src 'none'",
  "frame-src 'none'",
  "form-action 'none'",
  "base-uri 'self' blob:",
  'img-src data: blob:',
  'font-src data: blob:',
  'media-src data: blob:',
  "style-src 'unsafe-inline' data: blob:",
].join('; ')

function reorderKnownPairs(document: Document, order: LayoutSettings['readingOrder']): void {
  const sources = Array.from(document.querySelectorAll('.bilingual-source'))
  for (const source of sources) {
    const next = source.nextElementSibling
    const previous = source.previousElementSibling
    if (order === 'translation-first') {
      if (previous?.classList.contains('bilingual-translation')) continue
      if (next?.classList.contains('bilingual-translation')) source.parentNode?.insertBefore(next, source)
    } else if (previous?.classList.contains('bilingual-translation')) {
      source.parentNode?.insertBefore(source, previous)
    }
  }
}

export function prepareEpubDocument(
  document: Document,
  order: LayoutSettings['readingOrder'],
): void {
  document.querySelectorAll('script, iframe, frame, object, embed, form, meta[http-equiv="refresh"]')
    .forEach((element) => element.remove())

  for (const element of Array.from(document.querySelectorAll('*'))) {
    for (const attribute of Array.from(element.attributes)) {
      if (/^on/i.test(attribute.name) || attribute.name.toLowerCase() === 'srcdoc') {
        element.removeAttribute(attribute.name)
      } else if (/^\s*(?:javascript|vbscript)\s*:|^\s*data\s*:\s*text\/html\s*[,;]/i.test(attribute.value)) {
        element.removeAttribute(attribute.name)
      }
    }
  }

  let head = document.head
  const root = document.documentElement
  if (!head && root) {
    head = document.createElementNS(root.namespaceURI, 'head') as HTMLHeadElement
    root.insertBefore(head, root.firstChild)
  }
  if (head && !document.querySelector('meta[data-mollibrary-reader-csp]')) {
    const policy = document.createElement('meta')
    policy.httpEquiv = 'Content-Security-Policy'
    policy.content = READER_CSP
    policy.dataset.mollibraryReaderCsp = 'true'
    head.prepend(policy)
  }

  reorderKnownPairs(document, order)
}
