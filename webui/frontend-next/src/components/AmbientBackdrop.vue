<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useUiStore } from '../stores/ui'

interface StudyBubble {
  x: number
  y: number
  r: number
  vx: number
  vy: number
  alpha: number
  phase: number
  tint: string
  rimTint: string
}

interface CrispSnow {
  x: number
  y: number
  r: number
  vx: number
  vy: number
  alpha: number
  phase: number
  angle: number
  spin: number
  crystal: boolean
  tint: string
}

const ui = useUiStore()
const canvasRef = ref<HTMLCanvasElement | null>(null)

let rafId: number | null = null
let lastFrameTime = 0
let bubbles: StudyBubble[] = []
let flakes: CrispSnow[] = []
let width = 0
let height = 0
let pointerX = -9999
let pointerY = -9999
// 运行时跟随系统"减少动态效果"：开启立即停，解除后可恢复。
const reducedMotion = ref(false)
let motionQuery: MediaQueryList | null = null

function pickFrom<T>(items: readonly T[]): T {
  return items[Math.floor(Math.random() * items.length)]!
}

// 白天模式：沿用反重力星尘的墨绿/青绿/暖金书房色系，呈现清透上升泡沫粒子
function createBubble(randomY: boolean): StudyBubble {
  const palettes: readonly (readonly [string, string])[] = [
    ['62, 98, 75', '112, 162, 134'],
    ['88, 146, 140', '134, 192, 186'],
    ['174, 142, 82', '214, 186, 128'],
    ['74, 126, 108', '156, 182, 136'],
  ]
  const [tint, rimTint] = pickFrom(palettes)
  const depth = 0.35 + Math.random() * 0.95
  const r = 3.8 + depth * 10.5
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : (height || 800) + r * 2.4,
    r,
    vx: (Math.random() - 0.5) * 0.24,
    vy: -(0.28 + depth * 0.48),
    alpha: 0.32 + depth * 0.26,
    phase: Math.random() * Math.PI * 2,
    tint,
    rimTint,
  }
}

// 黑夜模式（纯黑底色）：高密度、更清晰的书房轻雪（清晰实心雪粒 + 少量精致六角雪晶）
function createSnow(randomY: boolean): CrispSnow {
  const palettes = ['248, 252, 255', '224, 238, 255', '255, 255, 255'] as const
  const crystal = Math.random() < 0.18
  const depth = 0.4 + Math.random() * 0.9
  const r = crystal ? 4.0 + Math.random() * 3.2 : 1.15 + depth * 2.15
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : -r * 2.5,
    r,
    vx: (Math.random() - 0.5) * 0.32,
    vy: (crystal ? 0.42 : 0.34) + depth * 0.72,
    alpha: crystal ? 0.56 + Math.random() * 0.32 : 0.48 + depth * 0.42,
    phase: Math.random() * Math.PI * 2,
    angle: Math.random() * Math.PI * 2,
    spin: (Math.random() - 0.5) * 0.02,
    crystal,
    tint: pickFrom(palettes),
  }
}

function targetBubbleCount(): number {
  if (width <= 0) return 0
  return width < 768 ? 28 : 58
}

function targetSnowCount(): number {
  if (width <= 0) return 0
  return width < 768 ? 54 : 112
}

function syncPools(): void {
  if (ui.theme === 'dark') {
    const want = targetSnowCount()
    while (flakes.length < want) flakes.push(createSnow(true))
    if (flakes.length > want) flakes.length = want
    bubbles = []
    return
  }
  const want = targetBubbleCount()
  while (bubbles.length < want) bubbles.push(createBubble(true))
  if (bubbles.length > want) bubbles.length = want
  flakes = []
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
  if (ui.theme === 'dark') {
    flakes = Array.from({ length: targetSnowCount() }, () => createSnow(true))
    bubbles = []
    return
  }
  bubbles = Array.from({ length: targetBubbleCount() }, () => createBubble(true))
  flakes = []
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
  const ctx = canvas?.getContext('2d')
  if (ctx) ctx.clearRect(0, 0, width, height)
}

function drawBubble(ctx: CanvasRenderingContext2D, b: StudyBubble, t: number): void {
  const pulse = 0.94 + 0.06 * Math.sin(t * 1.4 + b.phase)
  const r = b.r * pulse

  ctx.save()
  const fill = ctx.createRadialGradient(b.x - r * 0.3, b.y - r * 0.3, r * 0.08, b.x, b.y, r)
  fill.addColorStop(0, `rgba(255, 255, 255, ${Math.min(0.62, b.alpha * 0.9)})`)
  fill.addColorStop(0.58, `rgba(${b.tint}, ${b.alpha * 0.14})`)
  fill.addColorStop(1, `rgba(${b.rimTint}, ${b.alpha * 0.40})`)

  ctx.beginPath()
  ctx.arc(b.x, b.y, r, 0, Math.PI * 2)
  ctx.fillStyle = fill
  ctx.fill()

  ctx.lineWidth = r > 9 ? 1.35 : 1.05
  ctx.strokeStyle = `rgba(${b.tint}, ${Math.min(0.88, b.alpha * 0.95)})`
  ctx.stroke()

  // 内壁月牙反光弧
  if (r > 6) {
    ctx.beginPath()
    ctx.arc(b.x, b.y, r * 0.78, Math.PI * 1.12, Math.PI * 1.54)
    ctx.lineWidth = 1.25
    ctx.strokeStyle = `rgba(255, 255, 255, ${Math.min(0.75, b.alpha * 1.15)})`
    ctx.stroke()
  }

  // 顶部清透高光点
  ctx.beginPath()
  ctx.arc(b.x - r * 0.33, b.y - r * 0.33, Math.max(1.1, r * 0.2), 0, Math.PI * 2)
  ctx.fillStyle = `rgba(255, 255, 255, ${Math.min(0.95, b.alpha * 1.5)})`
  ctx.fill()
  ctx.restore()
}

function drawSnowCrystal(ctx: CanvasRenderingContext2D, f: CrispSnow): void {
  ctx.save()
  ctx.translate(f.x, f.y)
  ctx.rotate(f.angle)
  ctx.strokeStyle = `rgba(${f.tint}, ${f.alpha})`
  ctx.lineWidth = 1.15
  ctx.lineCap = 'round'

  const r = f.r
  for (let i = 0; i < 6; i += 1) {
    ctx.rotate(Math.PI / 3)
    ctx.beginPath()
    ctx.moveTo(0, 0)
    ctx.lineTo(0, -r)
    // 细枝晶杈
    ctx.moveTo(0, -r * 0.56)
    ctx.lineTo(r * 0.26, -r * 0.76)
    ctx.moveTo(0, -r * 0.56)
    ctx.lineTo(-r * 0.26, -r * 0.76)
    ctx.stroke()
  }

  ctx.beginPath()
  ctx.arc(0, 0, 1.2, 0, Math.PI * 2)
  ctx.fillStyle = `rgba(255, 255, 255, ${Math.min(0.95, f.alpha * 1.15)})`
  ctx.fill()
  ctx.restore()
}

function drawSnowFlake(ctx: CanvasRenderingContext2D, f: CrispSnow): void {
  if (f.crystal) {
    drawSnowCrystal(ctx, f)
    return
  }
  // 紧致微晕 + 明亮清晰实心雪点，保证纯黑背景下锐利透亮
  const halo = ctx.createRadialGradient(f.x, f.y, 0, f.x, f.y, f.r * 1.9)
  halo.addColorStop(0, `rgba(${f.tint}, ${f.alpha * 0.55})`)
  halo.addColorStop(1, `rgba(${f.tint}, 0)`)
  ctx.fillStyle = halo
  ctx.beginPath()
  ctx.arc(f.x, f.y, f.r * 1.9, 0, Math.PI * 2)
  ctx.fill()

  ctx.fillStyle = `rgba(${f.tint}, ${Math.min(0.96, f.alpha * 1.05)})`
  ctx.beginPath()
  ctx.arc(f.x, f.y, f.r * 0.72, 0, Math.PI * 2)
  ctx.fill()
}

function step(now: number): void {
  if (ui.effect === 'off' || reducedMotion.value || document.hidden) {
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
  const t = now * 0.001

  ctx.clearRect(0, 0, width, height)

  if (ui.theme === 'dark') {
    for (let i = 0; i < flakes.length; i += 1) {
      const f = flakes[i]!
      f.x += (f.vx + Math.sin(t * 0.85 + f.phase) * 0.36) * scale
      f.y += f.vy * scale
      if (f.crystal) f.angle += f.spin * scale

      if (pointerX > -9000) {
        const dx = f.x - pointerX
        const dy = f.y - pointerY
        const distSq = dx * dx + dy * dy
        if (distSq > 1 && distSq < 120 * 120) {
          const dist = Math.sqrt(distSq)
          const push = (1 - dist / 120) * 1.05 * scale
          f.x += (dx / dist) * push
          f.y += (dy / dist) * push * 0.45
        }
      }

      if (f.x < -16) f.x = width + 16
      else if (f.x > width + 16) f.x = -16
      if (f.y > height + 18) {
        flakes[i] = createSnow(false)
        continue
      }
      drawSnowFlake(ctx, f)
    }
    rafId = requestAnimationFrame(step)
    return
  }

  for (let i = 0; i < bubbles.length; i += 1) {
    const b = bubbles[i]!
    b.x += (b.vx + Math.sin(t * 0.9 + b.phase) * 0.3) * scale
    b.y += b.vy * scale

    if (pointerX > -9000) {
      const dx = b.x - pointerX
      const dy = b.y - pointerY
      const distSq = dx * dx + dy * dy
      if (distSq > 1 && distSq < 130 * 130) {
        const dist = Math.sqrt(distSq)
        const push = (1 - dist / 130) * 1.2 * scale
        b.x += (dx / dist) * push
        b.y += (dy / dist) * push
      }
    }

    if (b.x < -b.r * 2) b.x = width + b.r * 2
    else if (b.x > width + b.r * 2) b.x = -b.r * 2
    if (b.y < -b.r * 2.2) {
      bubbles[i] = createBubble(false)
      continue
    }
    drawBubble(ctx, b, t)
  }

  rafId = requestAnimationFrame(step)
}

function startLoop(): void {
  stopLoop()
  if (ui.effect === 'off' || reducedMotion.value || document.hidden) {
    clearCanvas()
    return
  }
  resizeCanvas()
  if ((ui.theme === 'dark' && !flakes.length) || (ui.theme === 'light' && !bubbles.length)) {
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

function onMotionPreferenceChange(event: MediaQueryListEvent): void {
  reducedMotion.value = event.matches
  resetParticles()
  startLoop()
}

onMounted(() => {
  if (typeof window.matchMedia === 'function') {
    motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
    reducedMotion.value = motionQuery.matches
    motionQuery.addEventListener('change', onMotionPreferenceChange)
  }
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
  motionQuery?.removeEventListener('change', onMotionPreferenceChange)
  motionQuery = null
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
      :class="ui.effect === 'on' && !reducedMotion ? 'ambient-aura-animated opacity-100' : 'opacity-65'"
    />
    <canvas
      v-show="ui.effect === 'on' && !reducedMotion"
      ref="canvasRef"
      class="absolute inset-0 h-full w-full"
    />
  </div>
</template>
