import { describe, expect, it } from 'vitest'
import {
  buildOnlyFilelist,
  buildTranslatePayload,
  clampSegmentChars,
  type TranslateFormState,
} from '../src/lib/translate-payload'

function form(overrides: Partial<TranslateFormState> = {}): TranslateFormState {
  return {
    book: 'fixture.epub',
    modelSource: 'cloud',
    sourceLanguage: 'auto',
    language: 'zh-hans',
    temperature: 1,
    profile: 'standard',
    segmentChars: 320,
    singleSentence: false,
    order: 'original_first',
    glossary: false,
    useContext: false,
    translateTags: 'p',
    translationStyle: '',
    prompt: '',
    proxy: '',
    trial: false,
    trialNum: 10,
    resume: null,
    onlyFilelist: '',
    ...overrides,
  }
}

describe('translation task payload', () => {
  it('never sends cloud credentials or endpoints from the browser form', () => {
    const payload = buildTranslatePayload(form({ modelSource: 'cloud' }))
    expect(payload).toMatchObject({ model_source: 'cloud', api_key: '', api_base: '', model_name: '' })
  })

  it('keeps local mode isolated from cloud credentials and supports separate trial output', () => {
    const payload = buildTranslatePayload(form({
      modelSource: 'local',
      profile: 'hymt_fast',
      trial: true,
      trialNum: 4,
      onlyFilelist: 'OPS/chapter2.xhtml',
      resume: false,
    }))
    expect(payload).toMatchObject({
      model_source: 'local', api_key: '', api_base: '', model_name: '',
      translation_profile: 'hymt_fast', test: true, test_num: 4,
      only_filelist: 'OPS/chapter2.xhtml', resume: false,
    })
  })

  it('sends the per-task single sentence mode', () => {
    expect(buildTranslatePayload(form({ singleSentence: true })).single_sentence).toBe(true)
  })

  it('sends Japanese ruby and AZW3 auto-export post-processing flags when enabled', () => {
    const payload = buildTranslatePayload(form({
      jaRuby: true, jaKana: true, jaLoans: false, jaShortPairs: true, autoExportAzw3: true,
    }))
    expect(payload).toMatchObject({
      ja_ruby: true, ja_kana: true, ja_loans: false, ja_short_pairs: true, auto_export_azw3: true,
    })
    const plain = buildTranslatePayload(form())
    expect(plain.ja_ruby).toBeUndefined()
    expect(plain.auto_export_azw3).toBeUndefined()
  })

  it('treats empty or complete chapter selection as all chapters and clamps segment size', () => {
    expect(buildOnlyFilelist([], 3)).toBe('')
    expect(buildOnlyFilelist(['a.xhtml', 'b.xhtml', 'c.xhtml'], 3)).toBe('')
    expect(buildOnlyFilelist(['b.xhtml', 'b.xhtml'], 3)).toBe('b.xhtml')
    expect(clampSegmentChars(-10)).toBe(0)
    expect(clampSegmentChars(6000)).toBe(5000)
    expect(clampSegmentChars(Number.NaN)).toBe(0)
  })
})
