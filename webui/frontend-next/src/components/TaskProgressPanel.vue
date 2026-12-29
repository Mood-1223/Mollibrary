<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  Activity, Check, CircleAlert, Clock, Gauge, Layers, LoaderCircle, Sparkles, Timer, Wifi, WifiOff,
} from 'lucide-vue-next'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import type { TaskHistoryPoint, TaskStatus } from '../api'
import { formatTimestamp } from '../utils/format'

const props = withDefaults(defineProps<{
  status: TaskStatus | null
  history: TaskHistoryPoint[]
  logs: string[]
  connected: boolean
  plannedRuby?: boolean
  plannedAzw3?: boolean
}>(), {
  plannedRuby: false,
  plannedAzw3: false,
})

const { t } = useI18n()

const nowSec = ref(Date.now() / 1000)
let tickTimer: ReturnType<typeof setInterval> | null = null

const state = computed(() => props.status?.state ?? 'idle')
const running = computed(() => state.value === 'running' || state.value === 'stopping')
const isIdle = computed(() => state.value === 'idle')

function syncTicker(): void {
  if (running.value) {
    nowSec.value = Date.now() / 1000
    if (tickTimer === null) {
      tickTimer = setInterval(() => {
        nowSec.value = Date.now() / 1000
      }, 1000)
    }
  } else if (tickTimer !== null) {
    clearInterval(tickTimer)
    tickTimer = null
  }
}

watch(running, syncTicker, { immediate: true })
onBeforeUnmount(() => {
  if (tickTimer !== null) {
    clearInterval(tickTimer)
    tickTimer = null
  }
})

const stateLabel = computed(() => {
  const keys: Record<string, string> = {
    idle: 'studio.taskIdle',
    running: 'studio.taskRunning',
    stopping: 'studio.taskStopping',
    completed: 'studio.taskCompleted',
    failed: 'studio.taskFailed',
  }
  return t(keys[state.value] ?? 'common.unavailable')
})

const pct = computed(() => {
  if (state.value === 'completed') return 100
  if (props.status?.pct !== null && props.status?.pct !== undefined) {
    return Math.max(0, Math.min(100, props.status.pct))
  }
  const total = props.status?.total ?? 0
  if (total > 0) return Math.max(0, Math.min(100, ((props.status?.done ?? 0) / total) * 100))
  return 0
})

const doneCount = computed(() => props.status?.done ?? 0)
const totalCount = computed(() => props.status?.total ?? null)
const remainingCount = computed(() => {
  if (totalCount.value === null) return null
  return Math.max(0, totalCount.value - doneCount.value)
})

const elapsedSeconds = computed<number | null>(() => {
  const started = props.status?.started_at
  if (!started) return null
  const end = running.value ? nowSec.value : (props.status?.finished_at ?? nowSec.value)
  return Math.max(0, Math.floor(end - started))
})

function formatDuration(sec: number | null): string {
  if (sec === null || !Number.isFinite(sec)) return '—'
  const s = Math.max(0, Math.floor(sec))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const rem = s % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return h > 0 ? `${pad(h)}:${pad(m)}:${pad(rem)}` : `${pad(m)}:${pad(rem)}`
}

const effectiveSpeed = computed<number | null>(() => {
  if (props.status?.speed != null && props.status.speed > 0) return props.status.speed
  const elapsed = elapsedSeconds.value
  if (elapsed && elapsed >= 5 && doneCount.value > 0) {
    return Math.round((doneCount.value / elapsed) * 600) / 10
  }
  return null
})

const etaText = computed(() => {
  if (state.value === 'completed') return '00:00'
  if (props.status?.eta) return props.status.eta
  if (running.value && remainingCount.value !== null && remainingCount.value > 0 && effectiveSpeed.value && effectiveSpeed.value > 0) {
    return formatDuration((remainingCount.value / effectiveSpeed.value) * 60)
  }
  return '—'
})

const stage = computed(() => {
  if (props.status?.stage) return props.status.stage
  if (state.value === 'completed') return 'completed'
  if (state.value === 'failed') return 'failed'
  if (state.value === 'stopping') return 'stopping'
  if (state.value === 'running') return doneCount.value > 0 ? 'translating' : 'preparing'
  return 'idle'
})

interface StepItem {
  id: 'translate' | 'ruby' | 'azw3' | 'done'
  label: string
  status: 'done' | 'active' | 'pending' | 'failed'
}

const steps = computed<StepItem[]>(() => {
  const plan = props.status?.plan
  const showRuby = Boolean(plan?.ja_ruby || stage.value === 'ruby' || (isIdle.value && props.plannedRuby))
  const showAzw3 = Boolean(plan?.auto_export_azw3 || stage.value === 'azw3' || (isIdle.value && props.plannedAzw3))
  const raw: Array<{ id: StepItem['id']; label: string }> = [
    { id: 'translate', label: t('studio.stageTranslate') },
  ]
  if (showRuby) raw.push({ id: 'ruby', label: t('studio.stageRuby') })
  if (showAzw3) raw.push({ id: 'azw3', label: t('studio.stageAzw3') })
  raw.push({ id: 'done', label: t('studio.stageDone') })

  const activeOrder = (id: StepItem['id']): number => raw.findIndex((item) => item.id === id)
  let currentIdx = -1
  if (stage.value === 'preparing' || stage.value === 'translating' || stage.value === 'stopping') {
    currentIdx = activeOrder('translate')
  } else if (stage.value === 'ruby') {
    currentIdx = activeOrder('ruby')
  } else if (stage.value === 'azw3') {
    currentIdx = activeOrder('azw3')
  } else if (stage.value === 'completed') {
    currentIdx = raw.length
  }

  return raw.map((item, idx) => {
    if (state.value === 'completed') return { ...item, status: 'done' }
    if (state.value === 'failed') {
      if (idx === 0) return { ...item, status: 'failed' }
      return { ...item, status: 'pending' }
    }
    if (currentIdx < 0) return { ...item, status: 'pending' }
    if (idx < currentIdx) return { ...item, status: 'done' }
    if (idx === currentIdx) return { ...item, status: 'active' }
    return { ...item, status: 'pending' }
  })
})

const latestLog = computed(() => {
  for (let i = props.logs.length - 1; i >= 0; i -= 1) {
    const line = props.logs[i]?.trim()
    if (line) return line
  }
  return ''
})

// Pure-SVG sparkline geometry (360 x 96)
const CHART_W = 360
const CHART_H = 96
const PAD_X = 8
const PAD_Y = 10

const chartPoints = computed(() => {
  const pts = props.history.filter((p) => Number.isFinite(p.t) && Number.isFinite(p.pct))
  if (pts.length < 2) return null
  const tMin = pts[0]!.t
  const tMax = Math.max(tMin + 1, pts[pts.length - 1]!.t)
  const innerW = CHART_W - PAD_X * 2
  const innerH = CHART_H - PAD_Y * 2

  const coords = pts.map((p, i) => {
    const x = tMax > tMin
      ? PAD_X + ((p.t - tMin) / (tMax - tMin)) * innerW
      : PAD_X + (i / (pts.length - 1)) * innerW
    const clampedPct = Math.max(0, Math.min(100, p.pct))
    const y = PAD_Y + innerH - (clampedPct / 100) * innerH
    return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)), pct: clampedPct, speed: p.speed ?? null }
  })

  const line = coords.map((c, idx) => `${idx === 0 ? 'M' : 'L'}${c.x},${c.y}`).join(' ')
  const last = coords[coords.length - 1]!
  const first = coords[0]!
  const baseY = PAD_Y + innerH
  const area = `${line} L${last.x},${baseY} L${first.x},${baseY} Z`

  const speeds = coords.map((c) => c.speed).filter((s): s is number => typeof s === 'number' && s > 0)
  const maxSpeed = speeds.length ? Math.max(...speeds) : 0
  const avgSpeed = speeds.length ? Math.round((speeds.reduce((a, b) => a + b, 0) / speeds.length) * 10) / 10 : null

  const speedBars = maxSpeed > 0
    ? coords
      .filter((c) => typeof c.speed === 'number' && c.speed > 0)
      .slice(-36)
      .map((c) => {
        const h = Math.max(3, ((c.speed ?? 0) / maxSpeed) * (innerH * 0.42))
        return { x: c.x, y: Number((baseY - h).toFixed(1)), h: Number(h.toFixed(1)) }
      })
    : []

  return {
    line,
    area,
    last,
    spanText: formatDuration(tMax - tMin),
    maxSpeed: maxSpeed > 0 ? Math.round(maxSpeed * 10) / 10 : null,
    avgSpeed,
    speedBars,
  }
})
</script>

<template>
  <Card class="overflow-hidden">
    <CardHeader class="pb-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <CardTitle class="flex items-center gap-2 text-base">
          <span
            class="inline-block size-2.5 rounded-full"
            :class="running ? 'animate-pulse bg-pine' : state === 'completed' ? 'bg-emerald-500' : state === 'failed' ? 'bg-danger' : 'bg-ink-soft/40'"
            aria-hidden="true"
          />
          <span>{{ t('studio.taskStatus') }}</span>
        </CardTitle>
        <div class="flex flex-wrap items-center gap-1.5">
          <Badge v-if="status?.plan?.trial" variant="outline">{{ t('studio.badgePreview') }}</Badge>
          <Badge v-if="status?.resume_used" variant="outline">{{ t('dashboard.taskResume') }}</Badge>
          <Badge :variant="running ? 'default' : state === 'failed' ? 'destructive' : 'secondary'">{{ stateLabel }}</Badge>
        </div>
      </div>
      <CardDescription class="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span class="flex items-center gap-1.5">
          <Wifi v-if="connected" class="size-3.5 text-pine" aria-hidden="true" />
          <WifiOff v-else class="size-3.5 text-ink-soft" aria-hidden="true" />
          {{ connected ? t('studio.streamConnected') : t('studio.streamDisconnected') }}
        </span>
        <span v-if="status?.book" class="max-w-[240px] overflow-hidden text-ellipsis whitespace-nowrap text-ink" :title="status.book">{{ status.book }}</span>
      </CardDescription>
    </CardHeader>

    <CardContent class="space-y-4 text-sm">
      <!-- Multi-stage pipeline stepper -->
      <div class="rounded-lg border border-line/80 bg-panel-soft/60 px-3 py-3">
        <ol class="flex items-start justify-between gap-1" :aria-label="t('studio.pipelineStages')">
          <li v-for="(step, idx) in steps" :key="step.id" class="relative flex min-w-0 flex-1 flex-col items-center gap-1.5 text-center">
            <div
              v-if="idx < steps.length - 1"
              class="pointer-events-none absolute left-1/2 top-2.5 h-0.5 w-full rounded-full transition-colors"
              :class="step.status === 'done' ? 'bg-pine' : 'bg-line'"
              aria-hidden="true"
            />
            <span
              class="relative z-10 flex size-5 shrink-0 items-center justify-center rounded-full border text-[10px] font-semibold transition-colors"
              :class="step.status === 'done'
                ? 'border-pine bg-pine text-paper'
                : step.status === 'active'
                  ? 'border-pine bg-accent-soft text-pine'
                  : step.status === 'failed'
                    ? 'border-danger bg-danger text-paper'
                    : 'border-line bg-panel text-ink-soft'"
            >
              <Check v-if="step.status === 'done'" class="size-3" />
              <LoaderCircle v-else-if="step.status === 'active'" class="size-3 animate-spin" />
              <CircleAlert v-else-if="step.status === 'failed'" class="size-3" />
              <span v-else>{{ idx + 1 }}</span>
            </span>
            <span
              class="whitespace-nowrap text-[11px] leading-tight"
              :class="step.status === 'active' ? 'font-semibold text-pine' : step.status === 'done' ? 'font-medium text-ink' : 'text-ink-soft'"
            >{{ step.label }}</span>
          </li>
        </ol>
        <p v-if="status?.stage_detail" class="mt-2 flex items-center gap-1.5 overflow-hidden text-ellipsis whitespace-nowrap text-xs text-pine" :title="status.stage_detail">
          <Sparkles class="size-3.5 shrink-0" aria-hidden="true" />
          <span class="overflow-hidden text-ellipsis whitespace-nowrap">{{ status.stage_detail }}</span>
        </p>
      </div>

      <!-- Hero progress readout + bar -->
      <div class="space-y-2">
        <div class="flex items-baseline justify-between gap-2">
          <div class="flex items-baseline gap-2">
            <span class="font-display text-3xl font-semibold tabular-nums tracking-tight text-ink">
              {{ pct.toFixed(pct > 0 && pct < 100 ? 1 : 0) }}%
            </span>
            <span class="text-xs text-ink-soft">{{ t('studio.progress') }}</span>
          </div>
          <div class="text-right text-xs tabular-nums text-ink-soft">
            <span class="font-medium text-ink">{{ doneCount }}</span>
            <span> / {{ totalCount ?? '—' }}</span>
            <span v-if="remainingCount !== null && state !== 'completed'" class="ml-1.5">
              ({{ t('studio.remainingCount', { n: remainingCount }) }})
            </span>
          </div>
        </div>
        <div
          class="relative h-3 w-full overflow-hidden rounded-full bg-panel-soft ring-1 ring-inset ring-line/70"
          role="progressbar"
          :aria-valuenow="Math.round(pct)"
          aria-valuemin="0"
          aria-valuemax="100"
          aria-label="Task progress"
        >
          <div
            class="h-full rounded-full transition-all duration-300 ease-out"
            :class="state === 'failed'
              ? 'bg-danger'
              : state === 'completed'
                ? 'bg-emerald-600 dark:bg-emerald-500'
                : 'bg-pine'"
            :style="{ width: `${Math.max(pct, running && pct < 2 ? 2 : 0)}%` }"
          />
          <div
            v-if="running"
            class="pointer-events-none absolute inset-0 animate-pulse bg-gradient-to-r from-transparent via-white/20 to-transparent"
            aria-hidden="true"
          />
        </div>
      </div>

      <!-- 4 metric tiles -->
      <div class="grid grid-cols-2 gap-2">
        <div class="rounded-lg border border-line/75 bg-panel-soft/45 px-2.5 py-2">
          <p class="flex items-center gap-1 text-[11px] text-ink-soft">
            <Timer class="size-3" aria-hidden="true" />{{ t('studio.elapsed') }}
          </p>
          <p class="mt-0.5 font-mono text-sm font-semibold tabular-nums text-ink">
            {{ formatDuration(elapsedSeconds) }}
          </p>
        </div>
        <div class="rounded-lg border border-line/75 bg-panel-soft/45 px-2.5 py-2">
          <p class="flex items-center gap-1 text-[11px] text-ink-soft">
            <Gauge class="size-3" aria-hidden="true" />{{ t('studio.speed') }}
          </p>
          <p class="mt-0.5 font-mono text-sm font-semibold tabular-nums text-ink">
            {{ effectiveSpeed != null ? `${effectiveSpeed} ${t('studio.speedUnit')}` : '—' }}
          </p>
        </div>
        <div class="rounded-lg border border-line/75 bg-panel-soft/45 px-2.5 py-2">
          <p class="flex items-center gap-1 text-[11px] text-ink-soft">
            <Clock class="size-3" aria-hidden="true" />{{ t('studio.eta') }}
          </p>
          <p class="mt-0.5 font-mono text-sm font-semibold tabular-nums text-ink">{{ etaText }}</p>
        </div>
        <div class="rounded-lg border border-line/75 bg-panel-soft/45 px-2.5 py-2">
          <p class="flex items-center gap-1 text-[11px] text-ink-soft">
            <Layers class="size-3" aria-hidden="true" />{{ t('studio.startedAt') }}
          </p>
          <p class="mt-0.5 overflow-hidden text-ellipsis whitespace-nowrap font-mono text-xs font-medium tabular-nums text-ink">
            {{ status?.started_at ? formatTimestamp(status.started_at) : '—' }}
          </p>
        </div>
      </div>

      <!-- Live progress + speed sparkline -->
      <div class="rounded-lg border border-line/75 bg-panel-soft/45 p-2.5">
        <div class="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-soft">
          <span class="flex items-center gap-1 font-medium text-ink">
            <Activity class="size-3.5 text-pine" aria-hidden="true" />{{ t('studio.progressCurve') }}
          </span>
          <span v-if="chartPoints" class="tabular-nums">
            <template v-if="chartPoints.avgSpeed !== null">
              {{ t('studio.avgSpeed', { v: chartPoints.avgSpeed }) }}
            </template>
            <template v-if="chartPoints.maxSpeed !== null">
              · {{ t('studio.peakSpeed', { v: chartPoints.maxSpeed }) }}
            </template>
          </span>
        </div>

        <div v-if="chartPoints" class="space-y-1">
          <svg
            :viewBox="`0 0 ${CHART_W} ${CHART_H}`"
            class="h-24 w-full overflow-visible"
            role="img"
            :aria-label="t('studio.progressCurve')"
          >
            <defs>
              <linearGradient id="mollibrary-progress-fill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stop-color="currentColor" stop-opacity="0.26" />
                <stop offset="100%" stop-color="currentColor" stop-opacity="0.02" />
              </linearGradient>
            </defs>
            <!-- Horizontal guide lines -->
            <line :x1="PAD_X" :x2="CHART_W - PAD_X" :y1="PAD_Y" :y2="PAD_Y" stroke="currentColor" stroke-opacity="0.12" stroke-dasharray="3 3" />
            <line :x1="PAD_X" :x2="CHART_W - PAD_X" :y1="CHART_H / 2" :y2="CHART_H / 2" stroke="currentColor" stroke-opacity="0.12" stroke-dasharray="3 3" />
            <line :x1="PAD_X" :x2="CHART_W - PAD_X" :y1="CHART_H - PAD_Y" :y2="CHART_H - PAD_Y" stroke="currentColor" stroke-opacity="0.18" />
            <!-- Optional throughput micro-bars -->
            <g class="text-pine/30">
              <rect
                v-for="(bar, i) in chartPoints.speedBars"
                :key="i"
                :x="bar.x - 1.5"
                :y="bar.y"
                width="3"
                :height="bar.h"
                rx="1"
                fill="currentColor"
              />
            </g>
            <!-- Area & Line -->
            <g class="text-pine">
              <path :d="chartPoints.area" fill="url(#mollibrary-progress-fill)" />
              <path :d="chartPoints.line" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />
              <circle :cx="chartPoints.last.x" :cy="chartPoints.last.y" r="3.5" fill="currentColor" />
              <circle v-if="running" :cx="chartPoints.last.x" :cy="chartPoints.last.y" r="7" fill="currentColor" fill-opacity="0.2" />
            </g>
          </svg>
          <div class="flex items-center justify-between text-[10px] tabular-nums text-ink-soft">
            <span>00:00</span>
            <span>{{ t('studio.curveSamples', { n: history.length }) }}</span>
            <span>{{ chartPoints.spanText }}</span>
          </div>
        </div>
        <p v-else class="py-5 text-center text-xs text-ink-soft">
          {{ t('studio.progressCurveEmpty') }}
        </p>
      </div>

      <!-- Latest activity line -->
      <div v-if="latestLog" class="rounded-md border border-line/70 bg-panel-soft/60 px-2.5 py-1.5 font-mono text-[11px] text-ink-soft">
        <span class="mr-1.5 font-sans font-medium text-ink">{{ t('studio.latestActivity') }}:</span>
        <span class="break-all">{{ latestLog }}</span>
      </div>

      <p v-if="status?.error_summary" class="rounded-md border border-danger/30 bg-danger/10 p-2.5 text-xs text-danger" role="alert">
        {{ status.error_summary }}
      </p>
    </CardContent>
  </Card>
</template>
