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
}

interface AcgBubble {
  x: number
  y: number
  r: number
  vx: number
  vy: number
  phase: number
  alpha: number
  tint: string
}

interface AcgStar {
  x: number
  y: number
  size: number
  phase: number
  speed: number
  alpha: number
  tint: string
}

const ui = useUiStore()
const canvasRef = ref<HTMLCanvasElement | null>(null)

let rafId: number | null = null
let lastFrameTime = 0
let particles: Particle[] = []
let petals: SakuraPetal[] = []
let bubbles: AcgBubble[] = []
let stars: AcgStar[] = []
let width = 0
let height = 0
let pointerX = -9999
let pointerY = -9999
let reducedMotion = false

function pickFrom<T>(items: readonly T[]): T {
  return items[Math.floor(Math.random() * items.length)]!
}

function pickTint(mode: 'antigravity' | 'snow', dark: boolean): string {
  if (mode === 'snow') {
    return dark ? '235, 245, 248' : '110, 146, 142'
  }
  const lightPalette = ['66, 100, 78', '92, 145, 138', '168, 140, 86']
  const darkPalette = ['133, 172, 146', '126, 188, 206', '175, 190, 232']
  return pickFrom(dark ? darkPalette : lightPalette)
}

function createParticle(randomY: boolean): Particle {
  const mode = ui.effect === 'snow' ? 'snow' : 'antigravity'
  const dark = ui.theme === 'dark'
  const depth = 0.4 + Math.random() * 0.85
  const r = mode === 'snow' ? 1.1 + depth * 2.1 : 1.0 + depth * 1.9
  const speed = mode === 'snow' ? 0.25 + depth * 0.55 : -(0.22 + depth * 0.48)
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : (mode === 'snow' ? -12 : (height || 800) + 12),
    r,
    vx: (Math.random() - 0.5) * 0.25,
    vy: speed,
    alpha: (dark ? 0.22 : 0.20) + depth * (dark ? 0.34 : 0.24),
    phase: Math.random() * Math.PI * 2,
    tint: pickTint(mode, dark),
  }
}

function createPetal(randomY: boolean): SakuraPetal {
  const dark = ui.theme === 'dark'
  const lightPalette = ['242, 152, 178', '250, 182, 202', '246, 168, 190', '252, 204, 218']
  const darkPalette = ['248, 174, 200', '234, 150, 188', '214, 166, 232', '254, 204, 224']
  const depth = 0.45 + Math.random() * 0.85
  const size = 5.5 + depth * 6.5
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : -size * 2,
    size,
    vx: 0.14 + Math.random() * 0.32,
    vy: 0.38 + depth * 0.52,
    angle: Math.random() * Math.PI * 2,
    spin: (Math.random() - 0.5) * 0.022,
    flutter: Math.random() * Math.PI * 2,
    flutterSpeed: 0.018 + Math.random() * 0.026,
    phase: Math.random() * Math.PI * 2,
    alpha: (dark ? 0.28 : 0.34) + depth * (dark ? 0.30 : 0.28),
    tint: pickFrom(dark ? darkPalette : lightPalette),
  }
}

function createBubble(randomY: boolean): AcgBubble {
  const dark = ui.theme === 'dark'
  const lightPalette = ['124, 194, 228', '238, 162, 194', '142, 202, 194']
  const darkPalette = ['142, 214, 248', '242, 174, 210', '162, 222, 214']
  const r = 4 + Math.random() * 10
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : (height || 800) + r * 2,
    r,
    vx: (Math.random() - 0.5) * 0.16,
    vy: -(0.24 + Math.random() * 0.42),
    phase: Math.random() * Math.PI * 2,
    alpha: (dark ? 0.22 : 0.24) + Math.random() * 0.22,
    tint: pickFrom(dark ? darkPalette : lightPalette),
  }
}

function createStar(): AcgStar {
  const dark = ui.theme === 'dark'
  const lightPalette = ['228, 168, 92', '234, 146, 176', '114, 182, 204']
  const darkPalette = ['255, 226, 148', '248, 184, 214', '166, 224, 252']
  return {
    x: Math.random() * (width || 1280),
    y: Math.random() * (height || 800),
    size: 3.5 + Math.random() * 5.5,
    phase: Math.random() * Math.PI * 2,
    speed: 1.1 + Math.random() * 1.4,
    alpha: (dark ? 0.26 : 0.22) + Math.random() * 0.26,
    tint: pickFrom(dark ? darkPalette : lightPalette),
  }
}

function targetCount(): number {
  if (width <= 0) return 0
  return width < 768 ? 22 : 46
}

function acgCounts(): { petals: number; bubbles: number; stars: number } {
  if (width <= 0) return { petals: 0, bubbles: 0, stars: 0 }
  return width < 768
    ? { petals: 11, bubbles: 5, stars: 7 }
    : { petals: 22, bubbles: 10, stars: 14 }
}

function syncPools(): void {
  if (ui.effect === 'acg') {
    const want = acgCounts()
    while (petals.length < want.petals) petals.push(createPetal(true))
    if (petals.length > want.petals) petals.length = want.petals
    while (bubbles.length < want.bubbles) bubbles.push(createBubble(true))
    if (bubbles.length > want.bubbles) bubbles.length = want.bubbles
    while (stars.length < want.stars) stars.push(createStar())
    if (stars.length > want.stars) stars.length = want.stars
    return
  }
  const want = targetCount()
  while (particles.length < want) particles.push(createParticle(true))
  if (particles.length > want) particles.length = want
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
  if (ui.effect === 'acg') {
    const want = acgCounts()
    petals = Array.from({ length: want.petals }, () => createPetal(true))
    bubbles = Array.from({ length: want.bubbles }, () => createBubble(true))
    stars = Array.from({ length: want.stars }, () => createStar())
    particles = []
    return
  }
  petals = []
  bubbles = []
  stars = []
  const want = targetCount()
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
  const tilt = 0.36 + 0.64 * Math.abs(Math.cos(p.flutter))
  ctx.save()
  ctx.translate(p.x, p.y)
  ctx.rotate(p.angle)
  ctx.scale(1, tilt)

  // 带花瓣缺口的柔和樱花轮廓（对应 AcgUI Sakura，纯 Canvas 零重排）
  ctx.beginPath()
  ctx.moveTo(0, -s * 0.85)
  ctx.bezierCurveTo(s * 0.78, -s * 0.95, s * 0.92, s * 0.25, 0, s * 0.88)
  ctx.bezierCurveTo(-s * 0.92, s * 0.25, -s * 0.78, -s * 0.95, 0, -s * 0.85)
  ctx.closePath()
  ctx.fillStyle = `rgba(${p.tint}, ${p.alpha})`
  ctx.fill()

  ctx.beginPath()
  ctx.ellipse(0, s * 0.1, s * 0.24, s * 0.36, 0, 0, Math.PI * 2)
  ctx.fillStyle = `rgba(255, 255, 255, ${p.alpha * 0.32})`
  ctx.fill()
  ctx.restore()
}

function drawBubble(ctx: CanvasRenderingContext2D, b: AcgBubble): void {
  ctx.save()
  ctx.beginPath()
  ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2)
  ctx.fillStyle = `rgba(${b.tint}, ${b.alpha * 0.14})`
  ctx.fill()
  ctx.lineWidth = 1.15
  ctx.strokeStyle = `rgba(${b.tint}, ${b.alpha * 0.85})`
  ctx.stroke()

  ctx.beginPath()
  ctx.arc(b.x - b.r * 0.32, b.y - b.r * 0.32, Math.max(1.1, b.r * 0.22), 0, Math.PI * 2)
  ctx.fillStyle = `rgba(255, 255, 255, ${Math.min(0.85, b.alpha * 1.1)})`
  ctx.fill()
  ctx.restore()
}

function drawStar(ctx: CanvasRenderingContext2D, st: AcgStar, t: number): void {
  const pulse = 0.5 + 0.5 * Math.sin(t * st.speed + st.phase)
  const a = st.alpha * (0.2 + 0.8 * pulse)
  if (a < 0.04) return
  const r = st.size * (0.72 + 0.36 * pulse)
  const inner = r * 0.22
  ctx.save()
  ctx.translate(st.x, st.y)
  ctx.beginPath()
  ctx.moveTo(0, -r)
  ctx.quadraticCurveTo(inner, -inner, r, 0)
  ctx.quadraticCurveTo(inner, inner, 0, r)
  ctx.quadraticCurveTo(-inner, inner, -r, 0)
  ctx.quadraticCurveTo(-inner, -inner, 0, -r)
  ctx.closePath()
  ctx.fillStyle = `rgba(${st.tint}, ${a})`
  ctx.fill()
  ctx.restore()
}

function stepAcg(ctx: CanvasRenderingContext2D, t: number, scale: number): void {
  // 1. 呼吸星芒（底层点缀）
  for (let i = 0; i < stars.length; i += 1) {
    drawStar(ctx, stars[i]!, t)
  }

  // 2. 上升气泡
  for (let i = 0; i < bubbles.length; i += 1) {
    const b = bubbles[i]!
    b.x += (b.vx + Math.sin(t * 0.9 + b.phase) * 0.22) * scale
    b.y += b.vy * scale
    if (b.x < -b.r * 2) b.x = width + b.r * 2
    else if (b.x > width + b.r * 2) b.x = -b.r * 2
    if (b.y < -b.r * 2) {
      bubbles[i] = createBubble(false)
      continue
    }
    drawBubble(ctx, b)
  }

  // 3. 樱花花瓣飘落（支持鼠标微风轻拂）
  for (let i = 0; i < petals.length; i += 1) {
    const p = petals[i]!
    const breeze = Math.sin(t * 0.95 + p.phase) * 0.42
    p.x += (p.vx + breeze) * scale
    p.y += p.vy * scale
    p.angle += p.spin * scale
    p.flutter += p.flutterSpeed * scale

    if (pointerX > -9000) {
      const dx = p.x - pointerX
      const dy = p.y - pointerY
      const distSq = dx * dx + dy * dy
      if (distSq > 1 && distSq < 120 * 120) {
        const dist = Math.sqrt(distSq)
        const push = (1 - dist / 120) * 1.05 * scale
        p.x += (dx / dist) * push
        p.y += (dy / dist) * push * 0.6
        p.angle += 0.04 * scale
      }
    }

    if (p.x > width + p.size * 2) p.x = -p.size * 2
    else if (p.x < -p.size * 2) p.x = width + p.size * 2
    if (p.y > height + p.size * 2) {
      petals[i] = createPetal(false)
      continue
    }
    drawPetal(ctx, p)
  }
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

  if (mode === 'acg') {
    stepAcg(ctx, t, scale)
    rafId = requestAnimationFrame(step)
    return
  }

  for (let i = 0; i < particles.length; i += 1) {
    const p = particles[i]!
    const sway = Math.sin(t * 0.8 + p.phase) * (mode === 'snow' ? 0.35 : 0.22)
    p.x += (p.vx + sway) * scale
    p.y += p.vy * scale

    // 反重力模式下鼠标轻触产生失重排斥偏移
    if (mode === 'antigravity' && pointerX > -9000) {
      const dx = p.x - pointerX
      const dy = p.y - pointerY
      const distSq = dx * dx + dy * dy
      if (distSq > 1 && distSq < 110 * 110) {
        const dist = Math.sqrt(distSq)
        const push = (1 - dist / 110) * 0.9 * scale
        p.x += (dx / dist) * push
        p.y += (dy / dist) * push
      }
    }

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
    const a = Math.max(0.06, Math.min(0.85, p.alpha * pulse))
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
  if (ui.effect === 'acg') {
    if (!petals.length && !bubbles.length && !stars.length) resetParticles()
  } else if (!particles.length) {
    resetParticles()
  }
  rafId = requestAnimationFrame(step)
}

function onPointerMove(ev: PointerEvent): void {
  pointerX = ev.clientX
  pointerY = ev.clientY
}

function onPointerLeave(): void {
  pointerX = -9999
  pointerY = -9999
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
  window.addEventListener('pointermove', onPointerMove, { passive: true })
  window.addEventListener('pointerleave', onPointerLeave)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onUnmounted(() => {
  stopLoop()
  window.removeEventListener('resize', resizeCanvas)
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerleave', onPointerLeave)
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
      class="ambient-aura absolute -inset-12 transition-opacity duration-500"
      :class="[
        ui.effect !== 'off' ? 'ambient-aura-animated opacity-100' : 'opacity-75',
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
