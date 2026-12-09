import type { ConfigUpdatePayload, ModelVerificationPayload } from '../api'

export type ModelSource = 'cloud' | 'local'
export type ApiStyle = 'auto' | 'openai' | 'anthropic'

export function effectiveApiStyle(style: ApiStyle, apiBase: string): 'openai' | 'anthropic' {
  if (style !== 'auto') return style
  return /\/anthropic/i.test(apiBase) ? 'anthropic' : 'openai'
}

export interface ModelSettingsForm {
  modelSource: ModelSource
  apiBase: string
  modelName: string
  apiKeyInput: string
  clearSavedKey: boolean
  apiStyle: ApiStyle
  temperature: number
  profile: 'standard' | 'inst_trans' | 'hymt_fast' | 'hymt_literary'
  segmentChars: number
  singleSentence: boolean
  glossary: boolean
  useContext: boolean
  prompt: string
}

/** Only send an API key when the user entered a replacement or explicitly asked to clear it. */
export function buildConfigUpdate(form: ModelSettingsForm): ConfigUpdatePayload {
  const cloud: NonNullable<ConfigUpdatePayload['cloud']> = {
    api_base: form.apiBase.trim(),
    model_name: form.modelName.trim(),
    api_style: form.apiStyle,
  }
  const key = form.apiKeyInput.trim()
  if (key) cloud.api_key = key
  else if (form.clearSavedKey) cloud.api_key = ''

  return {
    model_source: form.modelSource,
    cloud,
    temperature: form.temperature,
    translation_profile: form.profile,
    max_segment_chars: Math.min(5000, Math.max(0, Math.trunc(form.segmentChars || 0))),
    single_sentence: form.singleSentence,
    glossary: form.glossary,
    use_context: form.useContext,
    prompt: form.prompt,
  }
}

/** Existing credentials are represented by the server's masked marker, never by plaintext. */
export function keyForModelRequest(
  source: ModelSource,
  enteredKey: string,
  savedKeyMarker: string,
  savedKeySet: boolean,
): string {
  if (source === 'local') return ''
  return enteredKey.trim() || (savedKeySet ? savedKeyMarker : '')
}

export function buildVerificationPayload(
  form: ModelSettingsForm,
  key: string,
): ModelVerificationPayload {
  return {
    model_source: form.modelSource,
    api_key: form.modelSource === 'cloud' ? key : '',
    api_base: form.modelSource === 'cloud' ? form.apiBase.trim() : '',
    model_name: form.modelSource === 'cloud' ? form.modelName.trim() : '',
    api_style: form.modelSource === 'cloud' ? effectiveApiStyle(form.apiStyle, form.apiBase) : '',
    translation_profile: form.modelSource === 'local' || form.profile === 'inst_trans' ? form.profile : 'standard',
    language: 'zh-hans',
    source_language: 'auto',
  }
}
