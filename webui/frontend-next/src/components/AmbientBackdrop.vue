<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useUiStore } from '../stores/ui'

interface Particle {
  x: number
  y: number
  r: number
  vx: number
  vy: number
  alpha: number
  phase: number
  tint: string
}

interface SakuraPetal {
  x: number
  y: number
  size: number
  vx: number
  vy: number
  angle: number
  spin: number
  flutter: number
  flutterSpeed: number
  phase: number
  alpha: number
  tint: string
  tipTint: string
}

const ui = useUiStore()
const canvasRef = ref<HTMLCanvasElement | null>(null)

let rafId: number | null = null
let lastFrameTime = 0
let particles: Particle[] = []
let petals: SakuraPetal[] = []
let width = 0
let height = 0
let reducedMotion = false

function pickFrom<T>(items: readonly T[]): T {
  return items[Math.floor(Math.random() * items.length)]!
}

function pickTint(mode: 'antigravity' | 'snow', dark: boolean): string {
  if (mode === 'snow') {
    return dark ? '235, 245, 248' : '110, 146, 142'
  }
  const lightPalette = ['62, 98, 75', '88, 146, 140', '174, 142, 82']
  const darkPalette = ['232, 234, 242', '176, 196, 224', '196, 198, 212']
  return pickFrom(dark ? darkPalette : lightPalette)
}

function createParticle(randomY: boolean): Particle {
  const mode = ui.effect === 'snow' ? 'snow' : 'antigravity'
  const dark = ui.theme === 'dark'
  const depth = 0.4 + Math.random() * 0.85
  const r = mode === 'snow' ? 1.1 + depth * 2.1 : 1.0 + depth * 1.9
  const speed = mode === 'snow' ? 0.25 + depth * 0.52 : -(0.22 + depth * 0.46)
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : (mode === 'snow' ? -12 : (height || 800) + 12),
    r,
    vx: (Math.random() - 0.5) * 0.22,
    vy: speed,
    alpha: (dark ? 0.22 : 0.20) + depth * (dark ? 0.30 : 0.22),
    phase: Math.random() * Math.PI * 2,
    tint: pickTint(mode, dark),
  }
}

function createPetal(randomY: boolean): SakuraPetal {
  const dark = ui.theme === 'dark'
  const lightPalettes: readonly (readonly [string, string])[] = [
    ['248, 146, 182', '255, 218, 230'],
    ['252, 176, 202', '255, 236, 242'],
    ['242, 132, 174', '255, 206, 224'],
  ]
  const darkPalettes: readonly (readonly [string, string])[] = [
    ['250, 158, 198', '255, 224, 240'],
    ['236, 142, 190', '248, 208, 234'],
    ['255, 192, 220', '255, 236, 246'],
  ]
  const [tint, tipTint] = pickFrom(dark ? darkPalettes : lightPalettes)
  const depth = 0.45 + Math.random() * 0.8
  const size = 6 + depth * 5.5
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : -size * 2,
    size,
    vx: 0.16 + Math.random() * 0.3,
    vy: 0.38 + depth * 0.48,
    angle: Math.random() * Math.PI * 2,
    spin: (Math.random() - 0.5) * 0.024,
    flutter: Math.random() * Math.PI * 2,
    flutterSpeed: 0.02 + Math.random() * 0.025,
    phase: Math.random() * Math.PI * 2,
    alpha: (dark ? 0.34 : 0.44) + depth * 0.22,
    tint,
    tipTint,
  }
}

function targetCount(): number {
  if (width <= 0) return 0
  if (ui.effect === 'acg') return width < 768 ? 14 : 26
  return width < 768 ? 20 : 40
}

function syncPools(): void {
  const want = targetCount()
  if (ui.effect === 'acg') {
    while (petals.length < want) petals.push(createPetal(true))
    if (petals.length > want) petals.length = want
    particles = []
    return
  }
  while (particles.length < want) particles.push(createParticle(true))
  if (particles.length > want) particles.length = want
  petals = []
}

function resizeCanvas(): void {
  const canvas = canvasRef.value
  if (!canvas) return
  const dpr = Math.min(window.devicePixelRatio || 1, 2)
  width = window.innerWidth
  height = window.innerHeight
  canvas.width = Math.floor(width * dpr)
  canvas.height = Math.floor(height * dpr)
  canvas.style.width = `${width}px`
  canvas.style.height = `${height}px`
  const ctx = canvas.getContext('2d')
  if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  syncPools()
}

function resetParticles(): void {
  const want = targetCount()
  if (ui.effect === 'acg') {
    petals = Array.from({ length: want }, () => createPetal(true))
    particles = []
    return
  }
  petals = []
  particles = Array.from({ length: want }, () => createParticle(true))
}

function stopLoop(): void {
  if (rafId !== null) {
    cancelAnimationFrame(rafId)
    rafId = null
  }
  lastFrameTime = 0
}

function clearCanvas(): void {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (ctx) ctx.clearRect(0, 0, width, height)
}

function drawPetal(ctx: CanvasRenderingContext2D, p: SakuraPetal): void {
  const s = p.size
  const tilt = 0.34 + 0.66 * Math.abs(Math.cos(p.flutter))
  ctx.save()
  ctx.translate(p.x, p.y)
  ctx.rotate(p.angle)
  ctx.scale(1, tilt)

  ctx.beginPath()
  ctx.moveTo(0, -s * 0.62)
  ctx.bezierCurveTo(s * 0.34, -s * 1.04, s * 0.94, -s * 0.44, s * 0.7, s * 0.34)
  ctx.bezierCurveTo(s * 0.46, s * 0.82, s * 0.14, s * 0.96, 0, s * 0.98)
  ctx.bezierCurveTo(-s * 0.14, s * 0.96, -s * 0.46, s * 0.82, -s * 0.7, s * 0.34)
  ctx.bezierCurveTo(-s * 0.94, -s * 0.44, -s * 0.34, -s * 1.04, 0, -s * 0.62)
  ctx.closePath()

  const grad = ctx.createLinearGradient(0, -s, 0, s)
  grad.addColorStop(0, `rgba(${p.tipTint}, ${p.alpha})`)
  grad.addColorStop(1, `rgba(${p.tint}, ${p.alpha})`)
  ctx.fillStyle = grad
  ctx.fill()
  ctx.restore()
}

function step(now: number): void {
  if (ui.effect === 'off' || reducedMotion || document.hidden) {
    rafId = null
    lastFrameTime = 0
    return
  }
  const canvas = canvasRef.value
  const ctx = canvas?.getContext('2d')
  if (!canvas || !ctx) {
    rafId = null
    lastFrameTime = 0
    return
  }
  const dt = lastFrameTime > 0 ? Math.min(0.05, Math.max(0.001, (now - lastFrameTime) * 0.001)) : 1 / 60
  lastFrameTime = now
  const scale = dt * 60

  ctx.clearRect(0, 0, width, height)
  const mode = ui.effect
  const t = now * 0.001

  // 背景只保留单一粒子：acg 为单一樱花飘落，snow 为轻雪，antigravity 为星尘
  if (mode === 'acg') {
    for (let i = 0; i < petals.length; i += 1) {
      const p = petals[i]!
      p.x += (p.vx + Math.sin(t * 0.85 + p.phase) * 0.42) * scale
      p.y += p.vy * scale
      p.angle += p.spin * scale
      p.flutter += p.flutterSpeed * scale

      if (p.x > width + p.size * 2) p.x = -p.size * 2
      else if (p.x < -p.size * 2) p.x = width + p.size * 2
      if (p.y > height + p.size * 2) {
        petals[i] = createPetal(false)
        continue
      }
      drawPetal(ctx, p)
    }
    rafId = requestAnimationFrame(step)
    return
  }

  for (let i = 0; i < particles.length; i += 1) {
    const p = particles[i]!
    const sway = Math.sin(t * 0.8 + p.phase) * (mode === 'snow' ? 0.34 : 0.22)
    p.x += (p.vx + sway) * scale
    p.y += p.vy * scale

    if (p.x < -16) p.x = width + 16
    else if (p.x > width + 16) p.x = -16
    if (mode === 'snow' && p.y > height + 16) {
      particles[i] = createParticle(false)
      continue
    }
    if (mode === 'antigravity' && p.y < -16) {
      particles[i] = createParticle(false)
      continue
    }

    const pulse = mode === 'antigravity' ? 0.72 + 0.28 * Math.sin(t * 1.4 + p.phase) : 1
    const a = Math.max(0.06, Math.min(0.82, p.alpha * pulse))
    const grad = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, p.r * 2.2)
    grad.addColorStop(0, `rgba(${p.tint}, ${a})`)
    grad.addColorStop(0.55, `rgba(${p.tint}, ${a * 0.45})`)
    grad.addColorStop(1, `rgba(${p.tint}, 0)`)
    ctx.fillStyle = grad
    ctx.beginPath()
    ctx.arc(p.x, p.y, p.r * 2.2, 0, Math.PI * 2)
    ctx.fill()
  }

  rafId = requestAnimationFrame(step)
}

function startLoop(): void {
  stopLoop()
  if (ui.effect === 'off' || reducedMotion || document.hidden) {
    clearCanvas()
    return
  }
  resizeCanvas()
  if ((ui.effect === 'acg' && !petals.length) || (ui.effect !== 'acg' && !particles.length)) {
    resetParticles()
  }
  rafId = requestAnimationFrame(step)
}

function onVisibilityChange(): void {
  if (document.hidden) stopLoop()
  else startLoop()
}

onMounted(() => {
  reducedMotion = typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
  resizeCanvas()
  resetParticles()
  startLoop()
  window.addEventListener('resize', resizeCanvas)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onUnmounted(() => {
  stopLoop()
  window.removeEventListener('resize', resizeCanvas)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})

watch(() => [ui.effect, ui.theme] as const, () => {
  resetParticles()
  startLoop()
})
</script>

<template>
  <div class="pointer-events-none fixed inset-0 z-0 overflow-hidden" aria-hidden="true">
    <div
      class="ambient-aura absolute -inset-12 transition-all duration-500"
      :class="[
        ui.effect !== 'off' ? 'ambient-aura-animated opacity-100' : 'opacity-70',
        ui.effect === 'acg' ? 'ambient-aura-acg' : '',
      ]"
    />
    <canvas
      v-show="ui.effect !== 'off'"
      ref="canvasRef"
      class="absolute inset-0 h-full w-full"
    />
  </div>
</template>
