import type { TaskStartPayload } from '../api'

export type TranslateOrder = 'original_first' | 'translation_first' | 'single'
export type ModelSource = 'cloud' | 'local'
export type TranslationProfile = 'standard' | 'inst_trans' | 'hymt_fast' | 'hymt_literary'

export interface TranslateFormState {
  book: string
  modelSource: ModelSource
  sourceLanguage: string
  language: string
  temperature: number
  profile: TranslationProfile
  segmentChars: number
  singleSentence: boolean
  order: TranslateOrder
  glossary: boolean
  useContext: boolean
  translateTags: string
  translationStyle: string
  proxy: string
  prompt: string
  trial: boolean
  trialNum: number
  resume: boolean | null
  /** 由 buildOnlyFilelist 从勾选章节生成；空串 = 全书翻译。 */
  onlyFilelist: string
  jaRuby?: boolean
  jaKana?: boolean
  jaLoans?: boolean
  jaShortPairs?: boolean
  autoExportAzw3?: boolean
}

export const SEGMENT_PRESETS = [100, 160, 320, 640] as const
export const SEGMENT_MAX = 5000

/** 后端约束 max_segment_chars ∈ [0, 5000]，0 = 关闭。 */
export function clampSegmentChars(value: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.min(SEGMENT_MAX, Math.max(0, Math.trunc(value)))
}

/** 章节勾选 → only_filelist：勾选且为真子集时才传逗号分隔的 file_name 列表，
 * 全选/未选 = 全书翻译（与服务端语义一致，传空字符串）。 */
export function buildOnlyFilelist(selected: readonly string[], total: number): string {
  const unique = [...new Set(selected)].filter((s) => s.length > 0)
  if (unique.length === 0 || unique.length >= Math.max(total, 1)) return ''
  return unique.join(',')
}

/** 组装 POST /api/task/start 请求体。契约要点：
 * - 云端模式：api_key/api_base/model_name 一律传空，服务端回落已保存的云端配置
 *   （密钥永不落 localStorage、永不回传掩码值）；
 * - 本地模式：同样传空云端三字段，服务端按实时本地状态解析并做健康门禁；
 * - 试译：test + test_num（<=0 视为后端默认 10），可与 only_filelist 叠加；
 * - resume：null=自动 / true=强制续译 / false=从头开始。 */
export function buildTranslatePayload(form: TranslateFormState): TaskStartPayload {
  const trialNum = Math.trunc(form.trialNum)
  const payload: TaskStartPayload = {
    book: form.book,
    model_source: form.modelSource,
    model_name: '',
    api_key: '',
    api_base: '',
    language: form.language,
    source_language: form.sourceLanguage,
    temperature: form.temperature,
    translation_profile: form.profile,
    max_segment_chars: clampSegmentChars(form.segmentChars),
    single_sentence: form.singleSentence,
    single_translate: form.order === 'single',
    translation_first: form.order === 'translation_first',
    glossary: form.glossary,
    glossary_refresh: false,
    use_context: form.useContext,
    prompt: form.prompt.trim(),
    translate_tags: form.translateTags.trim(),
    translation_style: form.translationStyle.trim(),
    test: form.trial,
    test_num: Number.isFinite(trialNum) && trialNum > 0 ? trialNum : 10,
    proxy: form.proxy.trim(),
    only_filelist: form.onlyFilelist,
    resume: form.resume,
  }
  if (form.jaRuby) {
    payload.ja_ruby = true
    payload.ja_kana = form.jaKana ?? true
    payload.ja_loans = form.jaLoans ?? true
    payload.ja_short_pairs = form.jaShortPairs ?? false
  }
  if (form.autoExportAzw3) {
    payload.auto_export_azw3 = true
  }
  return payload
}
