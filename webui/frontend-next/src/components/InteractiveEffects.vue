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
  kind: 'petal' | 'star' | 'dot'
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
let reducedMotion = false

// 弹簧光标环状态（仅桌面鼠标生效）
let hasMouse = false
let pointerX = -200
let pointerY = -200
let ringX = -200
let ringY = -200
let ringRadius = 14
let targetRadius = 14
let ringRotation = 0
let hoveringInteractive = false
let pointerDown = false
let lastTrailX = -200
let lastTrailY = -200
let activeSpotlight: HTMLElement | null = null

let sparks: TrailSpark[] = []
let rings: ClickRing[] = []

function palette(): readonly string[] {
  const dark = ui.theme === 'dark'
  if (ui.effect === 'acg') {
    return dark
      ? ['250, 158, 198', '136, 206, 252', '255, 224, 154']
      : ['228, 92, 146', '104, 174, 232', '242, 168, 92']
  }
  if (ui.effect === 'snow') {
    return dark
      ? ['218, 240, 252', '156, 210, 238', '255, 255, 255']
      : ['96, 154, 166', '128, 178, 196', '78, 128, 120']
  }
  return dark
    ? ['138, 190, 162', '126, 196, 216', '202, 214, 246']
    : ['62, 108, 82', '86, 148, 142', '184, 146, 82']
}

function pickTint(): string {
  const set = palette()
  return set[Math.floor(Math.random() * set.length)]!
}

function ringAccent(): string {
  const dark = ui.theme === 'dark'
  if (ui.effect === 'acg') return dark ? '248, 156, 198' : '216, 84, 138'
  if (ui.effect === 'snow') return dark ? '186, 228, 248' : '92, 148, 158'
  return dark ? '138, 190, 162' : '62, 108, 82'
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
  if (rafId !== null || ui.effect === 'off' || reducedMotion || document.hidden) return
  rafId = requestAnimationFrame(step)
}

function drawFourPointStar(ctx: CanvasRenderingContext2D, r: number): void {
  const inner = r * 0.24
  ctx.beginPath()
  ctx.moveTo(0, -r)
  ctx.quadraticCurveTo(inner, -inner, r, 0)
  ctx.quadraticCurveTo(inner, inner, 0, r)
  ctx.quadraticCurveTo(-inner, inner, -r, 0)
  ctx.quadraticCurveTo(-inner, -inner, 0, -r)
  ctx.closePath()
}

function drawMiniPetal(ctx: CanvasRenderingContext2D, s: number): void {
  ctx.beginPath()
  ctx.moveTo(0, -s * 0.6)
  ctx.bezierCurveTo(s * 0.4, -s, s * 0.95, -s * 0.35, s * 0.65, s * 0.38)
  ctx.bezierCurveTo(s * 0.35, s * 0.85, 0, s, 0, s)
  ctx.bezierCurveTo(0, s, -s * 0.35, s * 0.85, -s * 0.65, s * 0.38)
  ctx.bezierCurveTo(-s * 0.95, -s * 0.35, -s * 0.4, -s, 0, -s * 0.6)
  ctx.closePath()
}

function spawnTrail(x: number, y: number): void {
  const kind: TrailSpark['kind'] =
    ui.effect === 'acg' ? (Math.random() < 0.55 ? 'star' : 'petal')
      : ui.effect === 'snow' ? 'star' : 'dot'
  sparks.push({
    x: x + (Math.random() - 0.5) * 6,
    y: y + (Math.random() - 0.5) * 6,
    vx: (Math.random() - 0.5) * 0.7,
    vy: (ui.effect === 'antigravity' ? -0.6 : 0.45) + (Math.random() - 0.5) * 0.5,
    size: kind === 'petal' ? 4 + Math.random() * 2.5 : 2.6 + Math.random() * 2.4,
    angle: Math.random() * Math.PI * 2,
    spin: (Math.random() - 0.5) * 0.14,
    life: 0,
    maxLife: 0.42 + Math.random() * 0.25,
    kind,
    tint: pickTint(),
  })
  if (sparks.length > 64) sparks.splice(0, sparks.length - 64)
}

function spawnClickBurst(x: number, y: number, onInteractive: boolean): void {
  const tint = ringAccent()
  // 双层点击波纹环（外环柔扩 + 内环锐闪）
  rings.push({
    x,
    y,
    r: 5,
    maxR: onInteractive ? 46 : 36,
    lineWidth: 1.8,
    life: 0,
    maxLife: 0.42,
    tint,
  })
  if (ui.effect === 'acg' || onInteractive) {
    rings.push({
      x,
      y,
      r: 2,
      maxR: onInteractive ? 28 : 22,
      lineWidth: 1.1,
      life: 0,
      maxLife: 0.32,
      tint: pickTint(),
    })
  }

  const count = ui.effect === 'acg' ? 10 : 7
  for (let i = 0; i < count; i += 1) {
    const theta = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.35
    const speed = (onInteractive ? 2.1 : 1.5) + Math.random() * 2.0
    const kind: TrailSpark['kind'] =
      ui.effect === 'acg' ? (i % 2 === 0 ? 'petal' : 'star')
        : ui.effect === 'snow' ? 'star' : 'dot'
    sparks.push({
      x,
      y,
      vx: Math.cos(theta) * speed,
      vy: Math.sin(theta) * speed - 0.4,
      size: kind === 'petal' ? 4.5 + Math.random() * 3 : 3.2 + Math.random() * 2.8,
      angle: theta,
      spin: (Math.random() - 0.5) * 0.18,
      life: 0,
      maxLife: 0.48 + Math.random() * 0.28,
      kind,
      tint: pickTint(),
    })
  }
  if (sparks.length > 84) sparks.splice(0, sparks.length - 84)
}

function triggerButtonRipple(target: HTMLElement, clientX: number, clientY: number): void {
  const button = target.closest('button, a[data-slot="button"]') as HTMLElement | null
  if (!button || button.hasAttribute('disabled')) return
  const rect = button.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return

  const size = Math.max(rect.width, rect.height) * 1.9
  const wave = document.createElement('span')
  wave.className = 'fx-ripple'
  wave.style.width = `${size}px`
  wave.style.height = `${size}px`
  wave.style.left = `${clientX - rect.left - size / 2}px`
  wave.style.top = `${clientY - rect.top - size / 2}px`
  button.appendChild(wave)
  window.setTimeout(() => wave.remove(), 560)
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
  if (ui.effect === 'off' || reducedMotion || document.hidden) {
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

  // 1. 弹簧跟随光标环（按压蓄力收缩 + 悬停按钮吸附放大 + AcgUI 旋转星角）
  if (hasMouse) {
    const follow = 1 - Math.pow(0.76, scale)
    ringX += (pointerX - ringX) * follow
    ringY += (pointerY - ringY) * follow
    targetRadius = pointerDown ? 8.5 : hoveringInteractive ? 20 : 12.5
    ringRadius += (targetRadius - ringRadius) * (1 - Math.pow(0.72, scale))
    ringRotation += (hoveringInteractive ? 0.036 : 0.014) * scale

    const accent = ringAccent()
    ctx.save()
    ctx.translate(ringX, ringY)

    // 柔和外光晕
    const glow = ctx.createRadialGradient(0, 0, ringRadius * 0.3, 0, 0, ringRadius * 1.45)
    glow.addColorStop(0, `rgba(${accent}, ${pointerDown ? 0.24 : hoveringInteractive ? 0.16 : 0.08})`)
    glow.addColorStop(1, `rgba(${accent}, 0)`)
    ctx.fillStyle = glow
    ctx.beginPath()
    ctx.arc(0, 0, ringRadius * 1.45, 0, Math.PI * 2)
    ctx.fill()

    // 光环主体
    ctx.rotate(ringRotation)
    ctx.beginPath()
    ctx.arc(0, 0, ringRadius, 0, Math.PI * 2)
    ctx.lineWidth = pointerDown ? 2 : hoveringInteractive ? 1.5 : 1.15
    ctx.strokeStyle = `rgba(${accent}, ${pointerDown ? 0.82 : hoveringInteractive ? 0.65 : 0.42})`
    if (hoveringInteractive && ui.effect === 'acg') {
      ctx.setLineDash([5, 4])
    }
    ctx.stroke()
    ctx.setLineDash([])

    // AcgUI 悬停交互元素时，环缘出现两颗旋转微星
    if (ui.effect === 'acg' && (hoveringInteractive || pointerDown)) {
      for (let k = 0; k < 2; k += 1) {
        ctx.save()
        ctx.rotate(k * Math.PI)
        ctx.translate(ringRadius, 0)
        drawFourPointStar(ctx, pointerDown ? 3.8 : 3.2)
        ctx.fillStyle = `rgba(${accent}, 0.9)`
        ctx.fill()
        ctx.restore()
      }
    }
    ctx.restore()
  }

  // 2. 点击扩散波纹环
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
    const alpha = (1 - p) * 0.72
    ctx.save()
    ctx.beginPath()
    ctx.arc(rp.x, rp.y, r, 0, Math.PI * 2)
    ctx.lineWidth = rp.lineWidth * (1 - p * 0.5)
    ctx.strokeStyle = `rgba(${rp.tint}, ${alpha})`
    ctx.stroke()
    ctx.restore()
  }

  // 3. 鼠标拖尾星屑 & 点击绽放粒子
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
    sp.vy = sp.vy * Math.pow(0.96, scale) + 0.04 * scale
    sp.angle += sp.spin * scale

    const p = sp.life / sp.maxLife
    const alpha = (1 - p) * 0.85
    const s = sp.size * (1 - p * 0.35)

    ctx.save()
    ctx.translate(sp.x, sp.y)
    ctx.rotate(sp.angle)
    ctx.fillStyle = `rgba(${sp.tint}, ${alpha})`
    if (sp.kind === 'petal') {
      drawMiniPetal(ctx, s)
      ctx.fill()
    } else if (sp.kind === 'star') {
      drawFourPointStar(ctx, s)
      ctx.fill()
    } else {
      ctx.beginPath()
      ctx.arc(0, 0, s * 0.65, 0, Math.PI * 2)
      ctx.fill()
    }
    ctx.restore()
  }

  // 空闲时自动休眠以省电，一旦有移动/粒子立即唤醒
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
  if (ui.effect === 'off' || reducedMotion) return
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
    const threshold = ui.effect === 'acg' ? 18 : 28
    if (dist >= threshold) {
      lastTrailX = ev.clientX
      lastTrailY = ev.clientY
      spawnTrail(ev.clientX, ev.clientY)
    }
    ensureLoop()
  }
}

function onPointerDown(ev: PointerEvent): void {
  if (ui.effect === 'off' || reducedMotion) return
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
  if (hasMouse && ui.effect !== 'off' && !reducedMotion) ensureLoop()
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

onMounted(() => {
  reducedMotion = typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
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
    v-show="ui.effect !== 'off'"
    ref="canvasRef"
    class="pointer-events-none fixed inset-0 z-50 h-full w-full"
    aria-hidden="true"
  />
</template>
