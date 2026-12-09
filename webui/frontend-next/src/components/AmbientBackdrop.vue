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

const ui = useUiStore()
const canvasRef = ref<HTMLCanvasElement | null>(null)

let rafId: number | null = null
let particles: Particle[] = []
let width = 0
let height = 0
let pointerX = -9999
let pointerY = -9999
let reducedMotion = false

function pickTint(mode: 'antigravity' | 'snow', dark: boolean): string {
  if (mode === 'snow') {
    return dark ? '235, 245, 248' : '110, 146, 142'
  }
  const lightPalette = ['66, 100, 78', '92, 145, 138', '168, 140, 86']
  const darkPalette = ['133, 172, 146', '126, 188, 206', '175, 190, 232']
  const set = dark ? darkPalette : lightPalette
  return set[Math.floor(Math.random() * set.length)]!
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

function targetCount(): number {
  if (width <= 0) return 0
  return width < 768 ? 22 : 46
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
  const want = targetCount()
  if (particles.length < want) {
    while (particles.length < want) particles.push(createParticle(true))
  } else if (particles.length > want) {
    particles.length = want
  }
}

function resetParticles(): void {
  const want = targetCount()
  particles = Array.from({ length: want }, () => createParticle(true))
}

function stopLoop(): void {
  if (rafId !== null) {
    cancelAnimationFrame(rafId)
    rafId = null
  }
}

function clearCanvas(): void {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (ctx) ctx.clearRect(0, 0, width, height)
}

function step(now: number): void {
  if (ui.effect === 'off' || reducedMotion || document.hidden) {
    rafId = null
    return
  }
  const canvas = canvasRef.value
  const ctx = canvas?.getContext('2d')
  if (!canvas || !ctx) {
    rafId = null
    return
  }
  ctx.clearRect(0, 0, width, height)
  const mode = ui.effect
  const t = now * 0.001

  for (let i = 0; i < particles.length; i += 1) {
    const p = particles[i]!
    const sway = Math.sin(t * 0.8 + p.phase) * (mode === 'snow' ? 0.35 : 0.22)
    p.x += p.vx + sway
    p.y += p.vy

    // 反重力模式下鼠标轻触产生失重排斥偏移
    if (mode === 'antigravity' && pointerX > -9000) {
      const dx = p.x - pointerX
      const dy = p.y - pointerY
      const distSq = dx * dx + dy * dy
      if (distSq > 1 && distSq < 110 * 110) {
        const dist = Math.sqrt(distSq)
        const push = (1 - dist / 110) * 0.9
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
  if (!particles.length) resetParticles()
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
      :class="ui.effect !== 'off' ? 'ambient-aura-animated opacity-100' : 'opacity-75'"
    />
    <canvas
      v-show="ui.effect !== 'off'"
      ref="canvasRef"
      class="absolute inset-0 h-full w-full"
    />
  </div>
</template>
