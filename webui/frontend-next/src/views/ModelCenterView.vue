<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  Check, CircleAlert, Cloud, Cpu, KeyRound, LoaderCircle, RefreshCw,
  Save, ShieldCheck, Wifi, WifiOff,
} from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { api, type AppConfig, type LocalModelHealth, type ModelVerificationResult } from '../api'
import {
  buildConfigUpdate,
  buildVerificationPayload,
  effectiveApiStyle,
  keyForModelRequest,
  type ApiStyle,
  type ModelSettingsForm,
} from '../lib/model-config'
import { errorMessage } from '../stores/library'

const { t } = useI18n()
const config = ref<AppConfig | null>(null)
const localHealth = ref<LocalModelHealth | null>(null)
const models = ref<string[]>([])
const verification = ref<ModelVerificationResult | null>(null)
const loading = ref(true)
const busy = ref(false)
const checkingLocal = ref(false)
const fetchingModels = ref(false)
const verifying = ref(false)
const pageError = ref('')
const modelError = ref('')
const notice = ref('')
const segmentChoice = ref<'160' | '320' | '640' | 'custom' | 'off' | 'sentence'>('320')

const form = reactive<ModelSettingsForm>({
  modelSource: 'cloud',
  apiBase: '',
  modelName: '',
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
})

const savedKeySet = computed(() => config.value?.cloud.api_key_set ?? false)
const savedKeyMarker = computed(() => config.value?.cloud.api_key ?? '')
const localReady = computed(() => localHealth.value?.available && localHealth.value?.healthy)

function readConfig(value: AppConfig): void {
  config.value = value
  form.modelSource = value.model_source === 'local' ? 'local' : 'cloud'
  form.apiBase = value.cloud?.api_base || ''
  form.modelName = value.cloud?.model_name || ''
  form.apiStyle = (value.cloud?.api_style || 'auto') as ApiStyle
  form.temperature = value.temperature ?? 1
  form.profile = value.translation_profile === 'hymt_fast' || value.translation_profile === 'hymt_literary'
    ? value.translation_profile
    : 'standard'
  form.segmentChars = Math.max(0, Math.min(5000, Math.trunc(value.max_segment_chars ?? 320)))
  form.singleSentence = !!value.single_sentence
  segmentChoice.value = form.singleSentence ? 'sentence'
    : [160, 320, 640].includes(form.segmentChars)
      ? String(form.segmentChars) as typeof segmentChoice.value
      : form.segmentChars > 0 ? 'custom' : 'off'
  form.glossary = !!value.glossary
  form.useContext = !!value.use_context
  form.prompt = value.prompt || ''
}

async function load(): Promise<void> {
  loading.value = true
  pageError.value = ''
  const [configResult, healthResult] = await Promise.allSettled([
    api.config(),
    api.localModelHealth(),
  ])
  if (configResult.status === 'fulfilled') readConfig(configResult.value)
  else pageError.value = errorMessage(configResult.reason)
  if (healthResult.status === 'fulfilled') localHealth.value = healthResult.value
  else if (!pageError.value) localHealth.value = {
    available: false, healthy: false, probe: 'error', models: [], hint: errorMessage(healthResult.reason),
  }
  loading.value = false
}

function setSegmentChoice(choice: typeof segmentChoice.value): void {
  segmentChoice.value = choice
  form.singleSentence = choice === 'sentence'
  if (choice === 'sentence') return
  if (choice === 'off') form.segmentChars = 0
  else if (choice !== 'custom') form.segmentChars = Number(choice)
  else if (form.segmentChars === 0 || [160, 320, 640].includes(form.segmentChars)) form.segmentChars = 480
}

watch(() => form.modelSource, (source) => {
  verification.value = null
  if (source === 'cloud' && form.profile !== 'standard') form.profile = 'standard'
})

function requestKey(): string {
  return keyForModelRequest(form.modelSource, form.apiKeyInput, savedKeyMarker.value, savedKeySet.value)
}

async function save(): Promise<void> {
  busy.value = true
  pageError.value = ''
  notice.value = ''
  try {
    const updated = await api.saveConfig(buildConfigUpdate(form))
    form.apiKeyInput = ''
    form.clearSavedKey = false
    readConfig(updated)
    notice.value = t('models.saved')
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function fetchModels(): Promise<void> {
  modelError.value = ''
  notice.value = ''
  if (!form.apiBase.trim()) {
    modelError.value = t('models.apiBaseRequired')
    return
  }
  fetchingModels.value = true
  try {
    const result = await api.fetchModels(
      form.apiBase.trim(),
      keyForModelRequest('cloud', form.apiKeyInput, savedKeyMarker.value, savedKeySet.value),
      effectiveApiStyle(form.apiStyle, form.apiBase),
    )
    if (!result.ok) {
      modelError.value = result.error || t('models.fetchFailed')
      return
    }
    models.value = result.models || []
    if (!form.modelName && models.value.length) form.modelName = models.value[0]!
    notice.value = t('models.modelsLoaded', { count: models.value.length })
  } catch (err) {
    modelError.value = errorMessage(err)
  } finally {
    fetchingModels.value = false
  }
}

async function verifyModel(): Promise<void> {
  verifying.value = true
  verification.value = null
  pageError.value = ''
  try {
    verification.value = await api.verifyModel(buildVerificationPayload(form, requestKey()))
    if (!verification.value.ok) pageError.value = t('models.verifyFailed')
  } catch (err) {
    pageError.value = errorMessage(err)
  } finally {
    verifying.value = false
  }
}

async function refreshLocal(): Promise<void> {
  checkingLocal.value = true
  pageError.value = ''
  try {
    localHealth.value = await api.localModelHealth()
  } catch (err) {
    localHealth.value = {
      available: false, healthy: false, probe: 'error', models: [], hint: errorMessage(err),
    }
  } finally {
    checkingLocal.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <header>
      <h2 class="text-lg font-semibold text-ink">{{ t('models.title') }}</h2>
      <p class="text-sm text-ink-soft">{{ t('models.subtitle') }}</p>
    </header>

    <div v-if="pageError" class="rounded-lg border border-danger/40 bg-danger/10 px-4 py-3 text-sm text-danger" role="alert">
      {{ pageError }}
    </div>
    <div v-if="notice" class="rounded-lg border border-pine/30 bg-accent-soft px-4 py-3 text-sm text-ink" role="status">
      {{ notice }}
    </div>

    <div class="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,1.15fr)_minmax(280px,0.85fr)]">
      <div class="min-w-0 space-y-4">
        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><Cpu class="size-4 text-pine" />{{ t('models.source') }}</CardTitle>
            <CardDescription>{{ t('models.sourceHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <fieldset class="flex flex-wrap gap-2" :disabled="loading || busy">
              <legend class="sr-only">{{ t('models.source') }}</legend>
              <Button type="button" size="sm" :variant="form.modelSource === 'cloud' ? 'default' : 'outline'" @click="form.modelSource = 'cloud'">
                <Cloud class="size-4" />{{ t('models.cloud') }}
              </Button>
              <Button type="button" size="sm" :variant="form.modelSource === 'local' ? 'default' : 'outline'" @click="form.modelSource = 'local'">
                <Cpu class="size-4" />{{ t('models.local') }}
              </Button>
            </fieldset>
            <div v-if="form.modelSource === 'local'" class="rounded-md border border-line bg-panel-soft p-3 text-sm" role="status">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex items-center gap-2">
                  <Badge :tone="localReady ? 'green' : 'amber'">{{ localReady ? t('models.localReady') : t('models.localUnavailable') }}</Badge>
                  <span class="text-xs text-ink-soft">{{ localHealth?.probe || '—' }}</span>
                </div>
                <Button type="button" size="sm" variant="outline" :disabled="checkingLocal" @click="void refreshLocal()">
                  <LoaderCircle v-if="checkingLocal" class="size-4 animate-spin" />
                  <RefreshCw v-else class="size-4" />{{ t('models.refresh') }}
                </Button>
              </div>
              <p v-if="localHealth?.model_name" class="mt-2">{{ t('models.model') }}: {{ localHealth.model_name }}</p>
              <p v-if="localHealth?.api_base" class="break-all text-xs text-ink-soft">{{ localHealth.api_base }}</p>
              <p v-if="localHealth?.hint" class="mt-2 text-xs text-ink-soft">{{ localHealth.hint }}</p>
              <p class="mt-3 text-xs text-ink-soft">{{ t('models.localSetupHint') }}</p>
              <p class="mt-1 text-[11px] font-medium text-ink-soft">Linux</p>
              <code class="mt-1 block select-all break-all rounded bg-panel px-2 py-1 font-mono text-xs">bash webui/start_webui.sh --setup-local</code>
              <p class="mt-2 text-[11px] font-medium text-ink-soft">Windows</p>
              <code class="mt-1 block select-all break-all rounded bg-panel px-2 py-1 font-mono text-xs">webui\start_webui.bat --setup-local</code>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><Cloud class="size-4 text-pine" />{{ t('models.cloudConfig') }}</CardTitle>
            <CardDescription>{{ t('models.cloudHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.apiBase') }}</span>
              <input v-model="form.apiBase" type="url" autocomplete="url" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" placeholder="https://api.openai.com/v1" :disabled="loading || busy" />
            </label>
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span class="flex items-center gap-1.5"><KeyRound class="size-3.5" />{{ t('models.apiKey') }}</span>
              <input v-model="form.apiKeyInput" type="password" autocomplete="off" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :placeholder="savedKeySet ? t('models.keySavedPlaceholder') : t('models.keyEmptyPlaceholder')" :disabled="loading || busy" />
              <span class="block text-xs font-normal text-ink-soft">{{ t('models.keyHint') }}</span>
            </label>
            <label v-if="savedKeySet" class="inline-flex items-center gap-2 text-sm text-ink">
              <input v-model="form.clearSavedKey" type="checkbox" class="accent-pine" :disabled="loading || busy || !!form.apiKeyInput" />
              {{ t('models.removeKey') }}
            </label>
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.apiStyle') }}</span>
              <select v-model="form.apiStyle" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || busy">
                <option value="auto">{{ t('models.styleAuto') }}</option>
                <option value="openai">{{ t('models.styleOpenAI') }}</option>
                <option value="anthropic">{{ t('models.styleAnthropic') }}</option>
              </select>
            </label>
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.model') }}</span>
              <input v-model="form.modelName" list="available-models" type="text" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :placeholder="t('models.modelPlaceholder')" :disabled="loading || busy" />
              <datalist id="available-models"><option v-for="model in models" :key="model" :value="model" /></datalist>
            </label>
            <div class="flex flex-wrap gap-2">
              <Button type="button" variant="outline" :disabled="loading || busy || fetchingModels" @click="void fetchModels()">
                <LoaderCircle v-if="fetchingModels" class="size-4 animate-spin" />
                <RefreshCw v-else class="size-4" />{{ t('models.fetchModels') }}
              </Button>
              <Button type="button" variant="outline" :disabled="loading || busy || verifying || (form.modelSource === 'local' && !localReady)" @click="void verifyModel()">
                <LoaderCircle v-if="verifying" class="size-4 animate-spin" />
                <ShieldCheck v-else class="size-4" />{{ t('models.verify') }}
              </Button>
            </div>
            <p v-if="modelError" class="rounded-md border border-warn/30 bg-warn/10 p-3 text-sm text-ink" role="alert">
              <span class="font-medium">{{ t('models.fetchFailed') }}:</span> {{ modelError }}
            </p>
            <p v-if="savedKeySet" class="flex items-center gap-1.5 text-xs text-ink-soft"><Check class="size-3.5 text-pine" />{{ t('models.keyAlreadySaved') }}</p>
          </CardContent>
        </Card>
      </div>

      <div class="min-w-0 space-y-4">
        <Card>
          <CardHeader>
            <CardTitle class="text-base">{{ t('models.defaults') }}</CardTitle>
            <CardDescription>{{ t('models.defaultsHint') }}</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.profile') }}</span>
              <select v-model="form.profile" class="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm" :disabled="loading || busy">
                <option value="standard">{{ t('models.profileStandard') }}</option>
                <option v-if="form.modelSource === 'local'" value="hymt_fast">{{ t('models.profileFast') }}</option>
                <option v-if="form.modelSource === 'local'" value="hymt_literary">{{ t('models.profileLiterary') }}</option>
              </select>
            </label>
            <div class="space-y-2">
              <label class="block text-sm font-medium text-ink">{{ t('models.segmentation') }}</label>
              <div class="flex flex-wrap gap-2">
                <Button v-for="choice in ['160','320','640','custom','off','sentence'] as const" :key="choice" type="button" size="sm" :variant="segmentChoice === choice ? 'default' : 'outline'" :disabled="loading || busy" @click="setSegmentChoice(choice)">
                  {{ choice === 'sentence' ? t('models.segmentSentence') : choice === 'off' ? t('models.segmentOff') : choice === 'custom' ? t('models.segmentCustom') : choice }}
                </Button>
              </div>
              <input v-if="segmentChoice === 'custom'" v-model.number="form.segmentChars" type="number" min="1" max="5000" class="w-full max-w-56 rounded-md border border-line bg-panel px-3 py-2 text-sm" :aria-label="t('models.segmentLength')" :disabled="loading || busy" />
              <p v-if="segmentChoice === 'sentence'" class="text-xs text-ink-soft">{{ t('models.segmentSentenceHint') }}</p>
            </div>
            <label class="block space-y-1.5 text-sm text-ink">
              <span>{{ t('models.temperature') }} · {{ form.temperature.toFixed(1) }}</span>
              <input v-model.number="form.temperature" type="range" min="0" max="2" step="0.1" class="w-full accent-pine" :disabled="loading || busy" />
            </label>
            <div class="flex flex-wrap gap-x-6 gap-y-3 text-sm text-ink">
              <label class="inline-flex items-center gap-2"><input v-model="form.glossary" type="checkbox" class="accent-pine" :disabled="loading || busy" />{{ t('models.glossary') }}</label>
              <label class="inline-flex items-center gap-2"><input v-model="form.useContext" type="checkbox" class="accent-pine" :disabled="loading || busy" />{{ t('models.context') }}</label>
            </div>
            <label class="block space-y-1.5 text-sm font-medium text-ink">
              <span>{{ t('models.prompt') }}</span>
              <textarea v-model="form.prompt" rows="4" class="w-full rounded-md border border-line bg-panel px-3 py-2 font-mono text-xs" :disabled="loading || busy" />
            </label>
            <Button class="w-full" :disabled="loading || busy || !config" @click="void save()">
              <LoaderCircle v-if="busy" class="size-4 animate-spin" />
              <Save v-else class="size-4" />{{ t('models.save') }}
            </Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base">
              <span>{{ t('models.verification') }}</span>
              <Badge v-if="verification" :tone="verification.ok ? 'green' : 'amber'">{{ verification.ok ? t('models.verifyPassed') : t('models.verifyNeedsAttention') }}</Badge>
            </CardTitle>
            <CardDescription>{{ t('models.verificationHint') }}</CardDescription>
          </CardHeader>
          <CardContent>
            <div v-if="verification" class="space-y-3 text-sm">
              <p class="flex items-center gap-2">
                <Check v-if="verification.stages.models.ok" class="size-4 text-pine" />
                <CircleAlert v-else class="size-4 text-warn" />
                {{ t('models.modelListStage') }} · {{ verification.stages.models.ms }} ms
                <span v-if="verification.stages.models.count != null">({{ verification.stages.models.count }})</span>
              </p>
              <p v-if="verification.stages.models.error" class="break-words text-xs text-ink-soft">{{ verification.stages.models.error }}</p>
              <p class="flex items-center gap-2">
                <Check v-if="verification.stages.translate.ok" class="size-4 text-pine" />
                <CircleAlert v-else class="size-4 text-warn" />
                {{ t('models.translationStage') }} · {{ verification.stages.translate.ms }} ms
              </p>
              <p v-if="verification.stages.translate.error" class="break-words text-xs text-ink-soft">{{ verification.stages.translate.error }}</p>
              <p v-if="verification.result_text" class="rounded-md bg-panel-soft p-3 text-xs leading-relaxed">{{ verification.result_text }}</p>
              <p v-if="verification.warnings.length" class="text-xs text-warn">{{ verification.warnings.join(' · ') }}</p>
            </div>
            <p v-else class="text-sm text-ink-soft">{{ t('models.noVerification') }}</p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle class="flex items-center gap-2 text-base"><KeyRound class="size-4 text-pine" />{{ t('models.privacyTitle') }}</CardTitle>
          </CardHeader>
          <CardContent class="text-sm leading-relaxed text-ink-soft">
            <p>{{ t('models.privacyHint') }}</p>
            <p class="mt-2 flex items-center gap-2">
              <Wifi v-if="localHealth?.healthy" class="size-4 text-pine" />
              <WifiOff v-else class="size-4" />
              {{ localHealth?.healthy ? t('models.localHealthy') : t('models.localNotHealthy') }}
            </p>
          </CardContent>
        </Card>
      </div>
    </div>
  </div>
</template>
