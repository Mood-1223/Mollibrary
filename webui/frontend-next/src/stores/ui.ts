import { defineStore } from 'pinia'
import { ref } from 'vue'
import { setLocale, type Locale } from '../i18n'

export type Theme = 'light' | 'dark'

const STORAGE_KEY = 'mollibrary.ui.v1'

interface PersistedUi {
  theme?: Theme
  locale?: Locale
}

function detectLocale(): Locale {
  return navigator.language.toLowerCase().startsWith('zh') ? 'zh-CN' : 'en'
}

export const useUiStore = defineStore('ui', () => {
  const theme = ref<Theme>('light')
  const locale = ref<Locale>(detectLocale())
  const mobileNavOpen = ref(false)

  function apply(): void {
    document.documentElement.classList.toggle('dark', theme.value === 'dark')
    document.documentElement.setAttribute('lang', locale.value)
    setLocale(locale.value)
  }

  function persist(): void {
    try {
      const data: PersistedUi = { theme: theme.value, locale: locale.value }
      localStorage.setItem(STORAGE_KEY, JSON.stringify(data))
    } catch {
      /* localStorage 不可用时静默降级为会话内记忆 */
    }
  }

  function init(): void {
    try {
      const raw = localStorage.getItem(STORAGE_KEY)
      if (raw) {
        const data = JSON.parse(raw) as PersistedUi
        if (data.theme === 'light' || data.theme === 'dark') theme.value = data.theme
        if (data.locale === 'zh-CN' || data.locale === 'en') locale.value = data.locale
      }
    } catch {
      /* 损坏的持久化数据按默认值处理 */
    }
    apply()
  }

  function toggleTheme(): void {
    theme.value = theme.value === 'light' ? 'dark' : 'light'
    apply()
    persist()
  }

  function setLocalePersisted(next: Locale): void {
    locale.value = next
    apply()
    persist()
  }

  function toggleLocale(): void {
    setLocalePersisted(locale.value === 'zh-CN' ? 'en' : 'zh-CN')
  }

  return { theme, locale, mobileNavOpen, init, toggleTheme, toggleLocale, setLocalePersisted }
})
