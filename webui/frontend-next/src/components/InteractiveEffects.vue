<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useUiStore } from '../stores/ui'

interface TrailSpark {
  x: number
  y: number
  vx: number
  vy: number
  size: number
  angle: number
  spin: number
  life: number
  maxLife: number
  kind: 'bubble' | 'snow' | 'star'
  tint: string
}

interface ClickRing {
  x: number
  y: number
  r: number
  maxR: number
  lineWidth: number
  life: number
  maxLife: number
  tint: string
}

const INTERACTIVE_SELECTOR = 'button, a, [role="button"], input, select, textarea, summary, label'
const SPOTLIGHT_SELECTOR = '[data-slot="card"], .studio-hero'

const ui = useUiStore()
const canvasRef = ref<HTMLCanvasElement | null>(null)

let rafId: number | null = null
let lastTime = 0
let width = 0
let height = 0
// 运行时跟随系统"减少动态效果"：开启立即停，解除后可恢复。
const reducedMotion = ref(false)
let motionQuery: MediaQueryList | null = null

// 弹簧光标环状态（仅桌面鼠标生效）
let hasMouse = false
let pointerX = -200
let pointerY = -200
let ringX = -200
let ringY = -200
let ringRadius = 13
let targetRadius = 13
let ringRotation = 0
let hoveringInteractive = false
let pointerDown = false
let lastTrailX = -200
let lastTrailY = -200
let activeSpotlight: HTMLElement | null = null

let sparks: TrailSpark[] = []
let rings: ClickRing[] = []

function palette(): readonly string[] {
  if (ui.theme === 'dark') {
    return ['248, 252, 255', '208, 232, 255', '228, 234, 246']
  }
  // 白天模式：反重力星尘的墨绿/青绿/暖金书房色系
  return ['62, 98, 75', '88, 146, 140', '174, 142, 82']
}

function pickTint(): string {
  const set = palette()
  return set[Math.floor(Math.random() * set.length)]!
}

function ringAccent(): string {
  return ui.theme === 'dark' ? '234, 242, 255' : '62, 108, 82'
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
}

function stopLoop(): void {
  if (rafId !== null) {
    cancelAnimationFrame(rafId)
    rafId = null
  }
  lastTime = 0
}

function clearCanvas(): void {
  const canvas = canvasRef.value
  const ctx = canvas?.getContext('2d')
  if (ctx) ctx.clearRect(0, 0, width, height)
}

function ensureLoop(): void {
  if (rafId !== null || ui.effect === 'off' || reducedMotion.value || document.hidden) return
  rafId = requestAnimationFrame(step)
}

function drawFourPointStar(ctx: CanvasRenderingContext2D, r: number): void {
  const inner = r * 0.22
  ctx.beginPath()
  ctx.moveTo(0, -r)
  ctx.quadraticCurveTo(inner, -inner, r, 0)
  ctx.quadraticCurveTo(inner, inner, 0, r)
  ctx.quadraticCurveTo(-inner, inner, -r, 0)
  ctx.quadraticCurveTo(-inner, -inner, 0, -r)
  ctx.closePath()
}

function drawMiniSnow(ctx: CanvasRenderingContext2D, r: number): void {
  for (let i = 0; i < 3; i += 1) {
    ctx.rotate(Math.PI / 3)
    ctx.beginPath()
    ctx.moveTo(0, -r)
    ctx.lineTo(0, r)
    ctx.stroke()
  }
}

function spawnTrail(x: number, y: number): void {
  const dark = ui.theme === 'dark'
  const kind: TrailSpark['kind'] = dark
    ? (Math.random() < 0.55 ? 'star' : 'snow')
    : (Math.random() < 0.65 ? 'bubble' : 'star')
  sparks.push({
    x: x + (Math.random() - 0.5) * 8,
    y: y + (Math.random() - 0.5) * 8,
    vx: (Math.random() - 0.5) * 0.75,
    vy: (dark ? 0.55 : -0.7) + (Math.random() - 0.5) * 0.45,
    size: kind === 'bubble' ? 2.8 + Math.random() * 3.4 : 2.8 + Math.random() * 2.6,
    angle: Math.random() * Math.PI * 2,
    spin: (Math.random() - 0.5) * 0.14,
    life: 0,
    maxLife: 0.48 + Math.random() * 0.28,
    kind,
    tint: pickTint(),
  })
  if (sparks.length > 78) sparks.splice(0, sparks.length - 78)
}

function spawnClickBurst(x: number, y: number, onInteractive: boolean): void {
  const tint = ringAccent()
  // 双层点击波纹环
  rings.push({
    x,
    y,
    r: 5,
    maxR: onInteractive ? 50 : 38,
    lineWidth: 1.9,
    life: 0,
    maxLife: 0.44,
    tint,
  })
  rings.push({
    x,
    y,
    r: 2,
    maxR: onInteractive ? 30 : 22,
    lineWidth: 1.15,
    life: 0,
    maxLife: 0.34,
    tint: pickTint(),
  })

  const dark = ui.theme === 'dark'
  const count = onInteractive ? 12 : 9
  for (let i = 0; i < count; i += 1) {
    const theta = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.32
    const speed = (onInteractive ? 2.2 : 1.6) + Math.random() * 2.1
    const kind: TrailSpark['kind'] = dark
      ? (i % 2 === 0 ? 'snow' : 'star')
      : (i % 3 === 0 ? 'star' : 'bubble')
    sparks.push({
      x,
      y,
      vx: Math.cos(theta) * speed,
      vy: Math.sin(theta) * speed + (dark ? 0.25 : -0.45),
      size: kind === 'bubble' ? 3.2 + Math.random() * 3.8 : 3.2 + Math.random() * 3.0,
      angle: theta,
      spin: (Math.random() - 0.5) * 0.18,
      life: 0,
      maxLife: 0.52 + Math.random() * 0.3,
      kind,
      tint: pickTint(),
    })
  }
  if (sparks.length > 96) sparks.splice(0, sparks.length - 96)
}

function triggerButtonRipple(target: HTMLElement, clientX: number, clientY: number): void {
  const button = target.closest('button, a[data-slot="button"]') as HTMLElement | null
  if (!button || button.hasAttribute('disabled')) return
  const rect = button.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return

  const size = Math.max(rect.width, rect.height) * 2.0
  const wave = document.createElement('span')
  wave.className = 'fx-ripple'
  wave.style.width = `${size}px`
  wave.style.height = `${size}px`
  wave.style.left = `${clientX - rect.left - size / 2}px`
  wave.style.top = `${clientY - rect.top - size / 2}px`
  button.appendChild(wave)
  window.setTimeout(() => wave.remove(), 580)
}

function updateSpotlight(target: HTMLElement | null, clientX: number, clientY: number): void {
  const card = target?.closest(SPOTLIGHT_SELECTOR) as HTMLElement | null
  if (activeSpotlight && activeSpotlight !== card) {
    activeSpotlight.removeAttribute('data-spotlight')
    activeSpotlight = null
  }
  if (!card || ui.effect === 'off') return
  const rect = card.getBoundingClientRect()
  card.style.setProperty('--mx', `${clientX - rect.left}px`)
  card.style.setProperty('--my', `${clientY - rect.top}px`)
  card.setAttribute('data-spotlight', '1')
  activeSpotlight = card
}

function clearSpotlight(): void {
  if (activeSpotlight) {
    activeSpotlight.removeAttribute('data-spotlight')
    activeSpotlight = null
  }
}

function step(now: number): void {
  if (ui.effect === 'off' || reducedMotion.value || document.hidden) {
    stopLoop()
    clearCanvas()
    return
  }
  const canvas = canvasRef.value
  const ctx = canvas?.getContext('2d')
  if (!canvas || !ctx) {
    stopLoop()
    return
  }
  const dt = lastTime > 0 ? Math.min(0.05, Math.max(0.001, (now - lastTime) * 0.001)) : 1 / 60
  lastTime = now
  const scale = dt * 60

  ctx.clearRect(0, 0, width, height)

  // 1. 弹簧光标环（按压收缩蓄力 + 悬停按钮吸附放大与旋转双星/双泡）
  if (hasMouse) {
    const follow = 1 - Math.pow(0.75, scale)
    ringX += (pointerX - ringX) * follow
    ringY += (pointerY - ringY) * follow
    targetRadius = pointerDown ? 8.5 : hoveringInteractive ? 21 : 13
    ringRadius += (targetRadius - ringRadius) * (1 - Math.pow(0.72, scale))
    ringRotation += (hoveringInteractive ? 0.036 : 0.014) * scale

    const accent = ringAccent()
    const dark = ui.theme === 'dark'
    ctx.save()
    ctx.translate(ringX, ringY)

    const glow = ctx.createRadialGradient(0, 0, ringRadius * 0.25, 0, 0, ringRadius * 1.5)
    glow.addColorStop(0, `rgba(${accent}, ${pointerDown ? 0.26 : hoveringInteractive ? 0.16 : 0.08})`)
    glow.addColorStop(1, `rgba(${accent}, 0)`)
    ctx.fillStyle = glow
    ctx.beginPath()
    ctx.arc(0, 0, ringRadius * 1.5, 0, Math.PI * 2)
    ctx.fill()

    ctx.rotate(ringRotation)
    ctx.beginPath()
    ctx.arc(0, 0, ringRadius, 0, Math.PI * 2)
    ctx.lineWidth = pointerDown ? 2.1 : hoveringInteractive ? 1.55 : 1.2
    ctx.strokeStyle = `rgba(${accent}, ${pointerDown ? 0.88 : hoveringInteractive ? 0.72 : 0.45})`
    if (hoveringInteractive) ctx.setLineDash([6, 4])
    ctx.stroke()
    ctx.setLineDash([])

    if (hoveringInteractive || pointerDown) {
      for (let k = 0; k < 2; k += 1) {
        ctx.save()
        ctx.rotate(k * Math.PI)
        ctx.translate(ringRadius, 0)
        if (dark) {
          drawFourPointStar(ctx, pointerDown ? 4.0 : 3.4)
          ctx.fillStyle = `rgba(${accent}, 0.94)`
          ctx.fill()
        } else {
          ctx.beginPath()
          ctx.arc(0, 0, pointerDown ? 3.2 : 2.7, 0, Math.PI * 2)
          ctx.fillStyle = 'rgba(255, 255, 255, 0.85)'
          ctx.fill()
          ctx.lineWidth = 1.15
          ctx.strokeStyle = `rgba(${accent}, 0.92)`
          ctx.stroke()
        }
        ctx.restore()
      }
    }
    ctx.restore()
  }

  // 2. 点击扩散双波纹环
  for (let i = rings.length - 1; i >= 0; i -= 1) {
    const rp = rings[i]!
    rp.life += dt
    if (rp.life >= rp.maxLife) {
      rings.splice(i, 1)
      continue
    }
    const p = rp.life / rp.maxLife
    const ease = 1 - Math.pow(1 - p, 3)
    const r = rp.r + (rp.maxR - rp.r) * ease
    const alpha = (1 - p) * 0.78
    ctx.save()
    ctx.beginPath()
    ctx.arc(rp.x, rp.y, r, 0, Math.PI * 2)
    ctx.lineWidth = rp.lineWidth * (1 - p * 0.48)
    ctx.strokeStyle = `rgba(${rp.tint}, ${alpha})`
    ctx.stroke()
    ctx.restore()
  }

  // 3. 鼠标拖尾与点击绽放粒子（白天：清透泡沫+微星；黑夜：清晰雪晶+冰星）
  for (let i = sparks.length - 1; i >= 0; i -= 1) {
    const sp = sparks[i]!
    sp.life += dt
    if (sp.life >= sp.maxLife) {
      sparks.splice(i, 1)
      continue
    }
    sp.x += sp.vx * scale
    sp.y += sp.vy * scale
    sp.vx *= Math.pow(0.95, scale)
    sp.vy = sp.vy * Math.pow(0.96, scale) + (sp.kind === 'bubble' ? -0.025 : 0.04) * scale
    sp.angle += sp.spin * scale

    const p = sp.life / sp.maxLife
    const alpha = (1 - p) * 0.9
    const s = sp.size * (sp.kind === 'bubble' ? (1 + p * 0.15) : (1 - p * 0.3))

    ctx.save()
    ctx.translate(sp.x, sp.y)
    ctx.rotate(sp.angle)
    if (sp.kind === 'bubble') {
      ctx.beginPath()
      ctx.arc(0, 0, s, 0, Math.PI * 2)
      ctx.fillStyle = `rgba(${sp.tint}, ${alpha * 0.18})`
      ctx.fill()
      ctx.lineWidth = 1.15
      ctx.strokeStyle = `rgba(${sp.tint}, ${alpha})`
      ctx.stroke()
      ctx.beginPath()
      ctx.arc(-s * 0.32, -s * 0.32, Math.max(0.8, s * 0.22), 0, Math.PI * 2)
      ctx.fillStyle = `rgba(255, 255, 255, ${alpha})`
      ctx.fill()
    } else if (sp.kind === 'snow') {
      ctx.strokeStyle = `rgba(${sp.tint}, ${alpha})`
      ctx.lineWidth = 1.15
      ctx.lineCap = 'round'
      drawMiniSnow(ctx, s)
    } else {
      drawFourPointStar(ctx, s)
      ctx.fillStyle = `rgba(${sp.tint}, ${alpha})`
      ctx.fill()
    }
    ctx.restore()
  }

  const ringSettled =
    !hasMouse || (Math.hypot(pointerX - ringX, pointerY - ringY) < 0.35 && Math.abs(targetRadius - ringRadius) < 0.15 && !hoveringInteractive)
  if (sparks.length === 0 && rings.length === 0 && ringSettled) {
    rafId = null
    lastTime = 0
    return
  }

  rafId = requestAnimationFrame(step)
}

function onPointerMove(ev: PointerEvent): void {
  if (ui.effect === 'off' || reducedMotion.value) return
  const target = ev.target as HTMLElement | null
  if (ev.pointerType !== 'touch') {
    if (!hasMouse) {
      ringX = ev.clientX
      ringY = ev.clientY
    }
    hasMouse = true
    pointerX = ev.clientX
    pointerY = ev.clientY
    hoveringInteractive = Boolean(target?.closest(INTERACTIVE_SELECTOR))
    updateSpotlight(target, ev.clientX, ev.clientY)

    const dist = Math.hypot(ev.clientX - lastTrailX, ev.clientY - lastTrailY)
    if (dist >= 16) {
      lastTrailX = ev.clientX
      lastTrailY = ev.clientY
      spawnTrail(ev.clientX, ev.clientY)
    }
    ensureLoop()
  }
}

function onPointerDown(ev: PointerEvent): void {
  if (ui.effect === 'off' || reducedMotion.value) return
  const target = ev.target as HTMLElement | null
  const onInteractive = Boolean(target?.closest(INTERACTIVE_SELECTOR))
  if (ev.pointerType !== 'touch') {
    pointerDown = true
    pointerX = ev.clientX
    pointerY = ev.clientY
  }
  if (target) triggerButtonRipple(target, ev.clientX, ev.clientY)
  spawnClickBurst(ev.clientX, ev.clientY, onInteractive)
  ensureLoop()
}

function onPointerUp(): void {
  pointerDown = false
  if (hasMouse && ui.effect === 'on' && !reducedMotion.value) ensureLoop()
}

function onPointerLeave(): void {
  hasMouse = false
  hoveringInteractive = false
  pointerDown = false
  clearSpotlight()
  if (sparks.length === 0 && rings.length === 0) clearCanvas()
}

function onVisibilityChange(): void {
  if (document.hidden) stopLoop()
  else if (hasMouse || sparks.length || rings.length) ensureLoop()
}

function onMotionPreferenceChange(event: MediaQueryListEvent): void {
  reducedMotion.value = event.matches
  if (reducedMotion.value) {
    sparks = []
    rings = []
    clearSpotlight()
    stopLoop()
    clearCanvas()
  } else {
    ensureLoop()
  }
}

onMounted(() => {
  if (typeof window.matchMedia === 'function') {
    motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
    reducedMotion.value = motionQuery.matches
    motionQuery.addEventListener('change', onMotionPreferenceChange)
  }
  resizeCanvas()
  window.addEventListener('resize', resizeCanvas)
  window.addEventListener('pointermove', onPointerMove, { passive: true })
  window.addEventListener('pointerdown', onPointerDown, { passive: true })
  window.addEventListener('pointerup', onPointerUp, { passive: true })
  window.addEventListener('pointercancel', onPointerUp, { passive: true })
  window.addEventListener('pointerleave', onPointerLeave)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onUnmounted(() => {
  stopLoop()
  clearSpotlight()
  motionQuery?.removeEventListener('change', onMotionPreferenceChange)
  motionQuery = null
  window.removeEventListener('resize', resizeCanvas)
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerdown', onPointerDown)
  window.removeEventListener('pointerup', onPointerUp)
  window.removeEventListener('pointercancel', onPointerUp)
  window.removeEventListener('pointerleave', onPointerLeave)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})

watch(() => ui.effect, (next) => {
  if (next === 'off') {
    sparks = []
    rings = []
    clearSpotlight()
    stopLoop()
    clearCanvas()
  }
})
</script>

<template>
  <canvas
    v-show="ui.effect === 'on' && !reducedMotion"
    ref="canvasRef"
    class="pointer-events-none fixed inset-0 z-50 h-full w-full"
    aria-hidden="true"
  />
</template>
