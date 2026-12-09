import { describe, expect, it } from 'vitest'
import {
  buildConfigUpdate,
  buildVerificationPayload,
  effectiveApiStyle,
  keyForModelRequest,
  type ModelSettingsForm,
} from '../src/lib/model-config'

function form(overrides: Partial<ModelSettingsForm> = {}): ModelSettingsForm {
  return {
    modelSource: 'cloud',
    apiBase: ' https://example.test/v1 ',
    modelName: ' model-a ',
    apiKeyInput: '',
    clearSavedKey: false,
    apiStyle: 'auto',
    temperature: 1,
    profile: 'standard',
    segmentChars: 320,
    singleSentence: false,
    glossary: false,
    useContext: false,
    prompt: '',
    ...overrides,
  }
}

describe('model settings payload', () => {
  it('leaves the saved key untouched when the key field is blank', () => {
    const payload = buildConfigUpdate(form())
    expect(payload.cloud).not.toHaveProperty('api_key')
    expect(payload.single_sentence).toBe(false)
    expect(payload.cloud).toMatchObject({ api_base: 'https://example.test/v1', model_name: 'model-a' })
  })

  it('persists the single sentence segmentation default', () => {
    expect(buildConfigUpdate(form({ singleSentence: true })).single_sentence).toBe(true)
  })

  it('sends a replacement or explicit removal only when requested', () => {
    expect(buildConfigUpdate(form({ apiKeyInput: '  new-secret  ' })).cloud?.api_key).toBe('new-secret')
    expect(buildConfigUpdate(form({ clearSavedKey: true })).cloud?.api_key).toBe('')
  })

  it('uses only a masked marker for saved cloud credentials and none for local mode', () => {
    expect(keyForModelRequest('cloud', '', '****abcd', true)).toBe('****abcd')
    expect(keyForModelRequest('cloud', ' new-key ', '****abcd', true)).toBe('new-key')
    expect(keyForModelRequest('local', 'new-key', '****abcd', true)).toBe('')
  })

  it('uses the selected provider key marker after a profile switch', () => {
    const firstProviderKey = keyForModelRequest('cloud', '', '****1111', true)
    const secondProviderKey = keyForModelRequest('cloud', '', '****2222', true)
    expect(firstProviderKey).toBe('****1111')
    expect(secondProviderKey).toBe('****2222')
  })

  it('never includes cloud credentials when verifying local inference', () => {
    const payload = buildVerificationPayload(form({ modelSource: 'local' }), '****abcd')
    expect(payload).toMatchObject({ model_source: 'local', api_key: '', api_base: '', model_name: '', api_style: '' })
  })

  it('resolves auto protocol from the endpoint before calling model-list or verify APIs', () => {
    expect(effectiveApiStyle('auto', 'https://gateway.test/anthropic')).toBe('anthropic')
    expect(effectiveApiStyle('auto', 'https://api.example.test/v1')).toBe('openai')
    expect(effectiveApiStyle('openai', 'https://gateway.test/anthropic')).toBe('openai')
    expect(buildVerificationPayload(form(), 'masked').api_style).toBe('openai')
  })

  it('keeps inst_trans profile enabled for both cloud and local verification', () => {
    expect(buildVerificationPayload(form({ modelSource: 'cloud', profile: 'inst_trans' }), 'k').translation_profile).toBe('inst_trans')
    expect(buildVerificationPayload(form({ modelSource: 'local', profile: 'inst_trans' }), '').translation_profile).toBe('inst_trans')
    expect(buildVerificationPayload(form({ modelSource: 'cloud', profile: 'hymt_fast' }), 'k').translation_profile).toBe('standard')
  })
})
