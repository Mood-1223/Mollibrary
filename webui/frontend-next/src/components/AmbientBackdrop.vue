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
  bokeh: boolean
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
  rimTint: string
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

interface ShootingStar {
  x: number
  y: number
  vx: number
  vy: number
  length: number
  life: number
  maxLife: number
  tint: string
}

interface ClickRipple {
  x: number
  y: number
  r: number
  maxR: number
  alpha: number
  tint: string
}

interface BurstPetal {
  x: number
  y: number
  vx: number
  vy: number
  size: number
  angle: number
  spin: number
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
let shootingStars: ShootingStar[] = []
let ripples: ClickRipple[] = []
let burstPetals: BurstPetal[] = []
let nextMeteorAt = 0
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
  const lightPalette = ['62, 98, 75', '88, 146, 140', '174, 142, 82']
  const darkPalette = ['133, 176, 149', '126, 192, 212', '178, 194, 236']
  return pickFrom(dark ? darkPalette : lightPalette)
}

function createParticle(randomY: boolean): Particle {
  const mode = ui.effect === 'snow' ? 'snow' : 'antigravity'
  const dark = ui.theme === 'dark'
  const depth = 0.4 + Math.random() * 0.9
  const r = mode === 'snow' ? 1.2 + depth * 2.4 : 1.1 + depth * 2.1
  const speed = mode === 'snow' ? 0.28 + depth * 0.58 : -(0.24 + depth * 0.5)
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : (mode === 'snow' ? -14 : (height || 800) + 14),
    r,
    vx: (Math.random() - 0.5) * 0.28,
    vy: speed,
    alpha: (dark ? 0.26 : 0.22) + depth * (dark ? 0.36 : 0.26),
    phase: Math.random() * Math.PI * 2,
    tint: pickTint(mode, dark),
  }
}

function createPetal(randomY: boolean, bokeh = false): SakuraPetal {
  const dark = ui.theme === 'dark'
  const lightPalettes: readonly (readonly [string, string])[] = [
    ['248, 146, 182', '255, 218, 230'],
    ['252, 176, 202', '255, 236, 242'],
    ['242, 130, 172', '255, 204, 222'],
    ['254, 194, 214', '255, 242, 246'],
  ]
  const darkPalettes: readonly (readonly [string, string])[] = [
    ['250, 158, 198', '255, 224, 240'],
    ['236, 138, 188', '246, 202, 232'],
    ['214, 154, 238', '244, 214, 255'],
    ['255, 192, 220', '255, 236, 246'],
  ]
  const [tint, tipTint] = pickFrom(dark ? darkPalettes : lightPalettes)
  const depth = bokeh ? 1.15 + Math.random() * 0.65 : 0.45 + Math.random() * 0.85
  const size = bokeh ? 13 + Math.random() * 9 : 6.5 + depth * 6.5
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : -size * 2.5,
    size,
    vx: (bokeh ? 0.28 : 0.18) + Math.random() * (bokeh ? 0.38 : 0.34),
    vy: (bokeh ? 0.55 : 0.42) + depth * 0.54,
    angle: Math.random() * Math.PI * 2,
    spin: (Math.random() - 0.5) * 0.026,
    flutter: Math.random() * Math.PI * 2,
    flutterSpeed: 0.022 + Math.random() * 0.028,
    phase: Math.random() * Math.PI * 2,
    alpha: bokeh
      ? (dark ? 0.16 : 0.22) + Math.random() * 0.14
      : (dark ? 0.42 : 0.52) + depth * (dark ? 0.28 : 0.24),
    tint,
    tipTint,
    bokeh,
  }
}

function createBubble(randomY: boolean): AcgBubble {
  const dark = ui.theme === 'dark'
  const palettes = dark
    ? [
        ['142, 214, 252', '246, 174, 214'],
        ['244, 170, 212', '156, 224, 252'],
        ['188, 174, 248', '250, 206, 232'],
      ]
    : [
        ['116, 194, 238', '246, 152, 192'],
        ['242, 156, 194', '128, 204, 242'],
        ['146, 206, 214', '244, 184, 210'],
      ]
  const [tint, rimTint] = pickFrom(palettes)!
  const r = 5 + Math.random() * 14
  return {
    x: Math.random() * (width || 1280),
    y: randomY ? Math.random() * (height || 800) : (height || 800) + r * 2.5,
    r,
    vx: (Math.random() - 0.5) * 0.2,
    vy: -(0.28 + Math.random() * 0.48),
    phase: Math.random() * Math.PI * 2,
    alpha: (dark ? 0.30 : 0.34) + Math.random() * 0.24,
    tint,
    rimTint,
  }
}

function createStar(): AcgStar {
  const dark = ui.theme === 'dark'
  const lightPalette = ['236, 166, 92', '238, 134, 174', '104, 182, 224']
  const darkPalette = ['255, 232, 160', '252, 176, 214', '158, 222, 255']
  return {
    x: Math.random() * (width || 1280),
    y: Math.random() * (height || 800) * 0.85,
    size: 4 + Math.random() * 7.5,
    phase: Math.random() * Math.PI * 2,
    speed: 1.2 + Math.random() * 1.8,
    alpha: (dark ? 0.36 : 0.28) + Math.random() * 0.34,
    tint: pickFrom(dark ? darkPalette : lightPalette),
  }
}

function spawnShootingStar(): void {
  const dark = ui.theme === 'dark'
  shootingStars.push({
    x: width * (0.25 + Math.random() * 0.7),
    y: height * (0.04 + Math.random() * 0.28),
    vx: -(6.5 + Math.random() * 4.5),
    vy: 2.8 + Math.random() * 2.2,
    length: 85 + Math.random() * 70,
    life: 0,
    maxLife: 0.75 + Math.random() * 0.45,
    tint: dark ? '245, 220, 255' : '240, 148, 192',
  })
}

function targetCount(): number {
  if (width <= 0) return 0
  return width < 768 ? 26 : 56
}

function acgCounts(): { petals: number; bokeh: number; bubbles: number; stars: number } {
  if (width <= 0) return { petals: 0, bokeh: 0, bubbles: 0, stars: 0 }
  return width < 768
    ? { petals: 16, bokeh: 6, bubbles: 8, stars: 12 }
    : { petals: 32, bokeh: 12, bubbles: 16, stars: 24 }
}

function syncPools(): void {
  if (ui.effect === 'acg') {
    const want = acgCounts()
    const totalPetals = want.petals + want.bokeh
    while (petals.length < totalPetals) {
      petals.push(createPetal(true, petals.length >= want.petals))
    }
    if (petals.length > totalPetals) petals.length = totalPetals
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
  shootingStars = []
  ripples = []
  burstPetals = []
  nextMeteorAt = performance.now() + 2800
  if (ui.effect === 'acg') {
    const want = acgCounts()
    petals = [
      ...Array.from({ length: want.petals }, () => createPetal(true, false)),
      ...Array.from({ length: want.bokeh }, () => createPetal(true, true)),
    ]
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

function drawPetalPath(ctx: CanvasRenderingContext2D, s: number): void {
  ctx.beginPath()
  // 带顶部花瓣小缺口的真实樱瓣贝塞尔曲线
  ctx.moveTo(0, -s * 0.62)
  ctx.bezierCurveTo(s * 0.34, -s * 1.05, s * 0.96, -s * 0.45, s * 0.72, s * 0.35)
  ctx.bezierCurveTo(s * 0.48, s * 0.82, s * 0.14, s * 0.96, 0, s * 0.98)
  ctx.bezierCurveTo(-s * 0.14, s * 0.96, -s * 0.48, s * 0.82, -s * 0.72, s * 0.35)
  ctx.bezierCurveTo(-s * 0.96, -s * 0.45, -s * 0.34, -s * 1.05, 0, -s * 0.62)
  ctx.closePath()
}

function drawPetal(ctx: CanvasRenderingContext2D, p: SakuraPetal): void {
  const s = p.size
  const tilt = 0.32 + 0.68 * Math.abs(Math.cos(p.flutter))
  ctx.save()
  ctx.translate(p.x, p.y)
  ctx.rotate(p.angle)
  ctx.scale(1, tilt)

  if (p.bokeh) {
    const glow = ctx.createRadialGradient(0, 0, s * 0.1, 0, 0, s * 1.15)
    glow.addColorStop(0, `rgba(${p.tipTint}, ${p.alpha * 1.15})`)
    glow.addColorStop(0.55, `rgba(${p.tint}, ${p.alpha * 0.8})`)
    glow.addColorStop(1, `rgba(${p.tint}, 0)`)
    ctx.fillStyle = glow
    ctx.beginPath()
    ctx.arc(0, 0, s * 1.15, 0, Math.PI * 2)
    ctx.fill()
    ctx.restore()
    return
  }

  drawPetalPath(ctx, s)
  const grad = ctx.createLinearGradient(0, -s, 0, s)
  grad.addColorStop(0, `rgba(${p.tipTint}, ${p.alpha})`)
  grad.addColorStop(1, `rgba(${p.tint}, ${p.alpha})`)
  ctx.fillStyle = grad
  ctx.fill()

  ctx.beginPath()
  ctx.ellipse(0, s * 0.12, s * 0.22, s * 0.38, 0, 0, Math.PI * 2)
  ctx.fillStyle = `rgba(255, 255, 255, ${p.alpha * 0.34})`
  ctx.fill()
  ctx.restore()
}

function drawBubble(ctx: CanvasRenderingContext2D, b: AcgBubble): void {
  ctx.save()
  const fillGrad = ctx.createRadialGradient(
    b.x - b.r * 0.3,
    b.y - b.r * 0.3,
    b.r * 0.08,
    b.x,
    b.y,
    b.r,
  )
  fillGrad.addColorStop(0, `rgba(255, 255, 255, ${b.alpha * 0.45})`)
  fillGrad.addColorStop(0.62, `rgba(${b.tint}, ${b.alpha * 0.12})`)
  fillGrad.addColorStop(1, `rgba(${b.rimTint}, ${b.alpha * 0.34})`)

  ctx.beginPath()
  ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2)
  ctx.fillStyle = fillGrad
  ctx.fill()

  ctx.lineWidth = 1.15
  ctx.strokeStyle = `rgba(${b.tint}, ${b.alpha * 0.85})`
  ctx.stroke()

  // 彩虹微弧反光
  ctx.beginPath()
  ctx.arc(b.x, b.y, b.r * 0.82, Math.PI * 1.12, Math.PI * 1.56)
  ctx.lineWidth = 1.4
  ctx.strokeStyle = `rgba(${b.rimTint}, ${Math.min(0.85, b.alpha * 1.1)})`
  ctx.stroke()

  // 顶部高光点
  ctx.beginPath()
  ctx.arc(b.x - b.r * 0.34, b.y - b.r * 0.34, Math.max(1.2, b.r * 0.2), 0, Math.PI * 2)
  ctx.fillStyle = `rgba(255, 255, 255, ${Math.min(0.92, b.alpha * 1.4)})`
  ctx.fill()
  ctx.restore()
}

function drawStar(ctx: CanvasRenderingContext2D, st: AcgStar, t: number): void {
  const pulse = 0.5 + 0.5 * Math.sin(t * st.speed + st.phase)
  const a = st.alpha * (0.16 + 0.84 * pulse)
  if (a < 0.04) return
  const r = st.size * (0.68 + 0.42 * pulse)
  const inner = r * 0.18
  ctx.save()
  ctx.translate(st.x, st.y)

  // 外层星晕
  const halo = ctx.createRadialGradient(0, 0, 0, 0, 0, r * 1.5)
  halo.addColorStop(0, `rgba(${st.tint}, ${a * 0.42})`)
  halo.addColorStop(1, `rgba(${st.tint}, 0)`)
  ctx.fillStyle = halo
  ctx.beginPath()
  ctx.arc(0, 0, r * 1.5, 0, Math.PI * 2)
  ctx.fill()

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

function stepAcg(ctx: CanvasRenderingContext2D, now: number, t: number, dt: number, scale: number): void {
  // 1. 闪烁星芒
  for (let i = 0; i < stars.length; i += 1) {
    drawStar(ctx, stars[i]!, t)
  }

  // 2. 偶发流星划过夜空/晴空
  if (now >= nextMeteorAt && shootingStars.length < 2) {
    spawnShootingStar()
    nextMeteorAt = now + 4800 + Math.random() * 5200
  }
  for (let i = shootingStars.length - 1; i >= 0; i -= 1) {
    const m = shootingStars[i]!
    m.life += dt
    if (m.life >= m.maxLife) {
      shootingStars.splice(i, 1)
      continue
    }
    m.x += m.vx * scale
    m.y += m.vy * scale
    const ratio = Math.sin((m.life / m.maxLife) * Math.PI)
    const norm = Math.hypot(m.vx, m.vy) || 1
    const tailX = m.x - (m.vx / norm) * m.length
    const tailY = m.y - (m.vy / norm) * m.length
    const grad = ctx.createLinearGradient(m.x, m.y, tailX, tailY)
    grad.addColorStop(0, `rgba(255, 255, 255, ${0.82 * ratio})`)
    grad.addColorStop(0.3, `rgba(${m.tint}, ${0.58 * ratio})`)
    grad.addColorStop(1, `rgba(${m.tint}, 0)`)
    ctx.save()
    ctx.strokeStyle = grad
    ctx.lineWidth = 1.8
    ctx.lineCap = 'round'
    ctx.beginPath()
    ctx.moveTo(m.x, m.y)
    ctx.lineTo(tailX, tailY)
    ctx.stroke()
    ctx.restore()
  }

  // 3. 虹彩气泡上升
  for (let i = 0; i < bubbles.length; i += 1) {
    const b = bubbles[i]!
    b.x += (b.vx + Math.sin(t * 0.95 + b.phase) * 0.28) * scale
    b.y += b.vy * scale
    if (b.x < -b.r * 2) b.x = width + b.r * 2
    else if (b.x > width + b.r * 2) b.x = -b.r * 2
    if (b.y < -b.r * 2) {
      bubbles[i] = createBubble(false)
      continue
    }
    drawBubble(ctx, b)
  }

  // 4. 双景深樱花飘落 + 鼠标微风吹散
  for (let i = 0; i < petals.length; i += 1) {
    const p = petals[i]!
    const breeze = Math.sin(t * 0.9 + p.phase) * (p.bokeh ? 0.65 : 0.48)
    p.x += (p.vx + breeze) * scale
    p.y += p.vy * scale
    p.angle += p.spin * scale
    p.flutter += p.flutterSpeed * scale

    if (pointerX > -9000) {
      const dx = p.x - pointerX
      const dy = p.y - pointerY
      const distSq = dx * dx + dy * dy
      const radius = p.bokeh ? 150 : 135
      if (distSq > 1 && distSq < radius * radius) {
        const dist = Math.sqrt(distSq)
        const push = (1 - dist / radius) * 1.45 * scale
        p.x += (dx / dist) * push
        p.y += (dy / dist) * push * 0.55
        p.angle += 0.055 * scale
      }
    }

    if (p.x > width + p.size * 2.5) p.x = -p.size * 2.5
    else if (p.x < -p.size * 2.5) p.x = width + p.size * 2.5
    if (p.y > height + p.size * 2.5) {
      petals[i] = createPetal(false, p.bokeh)
      continue
    }
    drawPetal(ctx, p)
  }

  // 5. 点击樱花涟漪与绽放花瓣
  for (let i = ripples.length - 1; i >= 0; i -= 1) {
    const rp = ripples[i]!
    rp.r += 1.9 * scale
    rp.alpha *= Math.pow(0.94, scale)
    if (rp.r >= rp.maxR || rp.alpha < 0.02) {
      ripples.splice(i, 1)
      continue
    }
    ctx.save()
    ctx.beginPath()
    ctx.arc(rp.x, rp.y, rp.r, 0, Math.PI * 2)
    ctx.lineWidth = 1.4
    ctx.strokeStyle = `rgba(${rp.tint}, ${rp.alpha})`
    ctx.stroke()
    ctx.restore()
  }

  for (let i = burstPetals.length - 1; i >= 0; i -= 1) {
    const bp = burstPetals[i]!
    bp.x += bp.vx * scale
    bp.y += bp.vy * scale
    bp.vy += 0.035 * scale
    bp.vx *= Math.pow(0.985, scale)
    bp.angle += bp.spin * scale
    bp.alpha -= 0.014 * scale
    if (bp.alpha <= 0.02) {
      burstPetals.splice(i, 1)
      continue
    }
    ctx.save()
    ctx.translate(bp.x, bp.y)
    ctx.rotate(bp.angle)
    drawPetalPath(ctx, bp.size)
    ctx.fillStyle = `rgba(${bp.tint}, ${bp.alpha})`
    ctx.fill()
    ctx.restore()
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
    stepAcg(ctx, now, t, dt, scale)
    rafId = requestAnimationFrame(step)
    return
  }

  // 反重力模式：鼠标附近微弱星轨连线
  if (mode === 'antigravity' && pointerX > -9000) {
    const lineTint = ui.theme === 'dark' ? '133, 180, 156' : '66, 108, 86'
    ctx.save()
    ctx.lineWidth = 0.8
    for (let i = 0; i < particles.length; i += 1) {
      const a = particles[i]!
      const da = Math.hypot(a.x - pointerX, a.y - pointerY)
      if (da > 150) continue
      for (let j = i + 1; j < particles.length; j += 1) {
        const b = particles[j]!
        const d = Math.hypot(a.x - b.x, a.y - b.y)
        if (d < 105) {
          ctx.strokeStyle = `rgba(${lineTint}, ${(1 - d / 105) * (1 - da / 150) * 0.24})`
          ctx.beginPath()
          ctx.moveTo(a.x, a.y)
          ctx.lineTo(b.x, b.y)
          ctx.stroke()
        }
      }
    }
    ctx.restore()
  }

  for (let i = 0; i < particles.length; i += 1) {
    const p = particles[i]!
    const sway = Math.sin(t * 0.8 + p.phase) * (mode === 'snow' ? 0.36 : 0.24)
    p.x += (p.vx + sway) * scale
    p.y += p.vy * scale

    // 反重力模式下鼠标轻触产生失重排斥偏移
    if (mode === 'antigravity' && pointerX > -9000) {
      const dx = p.x - pointerX
      const dy = p.y - pointerY
      const distSq = dx * dx + dy * dy
      if (distSq > 1 && distSq < 120 * 120) {
        const dist = Math.sqrt(distSq)
        const push = (1 - dist / 120) * 0.95 * scale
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
    const a = Math.max(0.08, Math.min(0.88, p.alpha * pulse))
    const grad = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, p.r * 2.4)
    grad.addColorStop(0, `rgba(${p.tint}, ${a})`)
    grad.addColorStop(0.55, `rgba(${p.tint}, ${a * 0.45})`)
    grad.addColorStop(1, `rgba(${p.tint}, 0)`)
    ctx.fillStyle = grad
    ctx.beginPath()
    ctx.arc(p.x, p.y, p.r * 2.4, 0, Math.PI * 2)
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

function onPointerDown(ev: PointerEvent): void {
  if (ui.effect !== 'acg' || reducedMotion || document.hidden) return
  const dark = ui.theme === 'dark'
  ripples.push({
    x: ev.clientX,
    y: ev.clientY,
    r: 6,
    maxR: 62,
    alpha: dark ? 0.48 : 0.42,
    tint: dark ? '244, 162, 206' : '236, 128, 174',
  })
  const tints = dark
    ? ['250, 166, 204', '146, 212, 252', '224, 172, 246']
    : ['248, 146, 184', '254, 186, 210', '132, 198, 240']
  for (let i = 0; i < 7; i += 1) {
    const theta = (Math.PI * 2 * i) / 7 + Math.random() * 0.45
    const spd = 1.2 + Math.random() * 2.0
    burstPetals.push({
      x: ev.clientX,
      y: ev.clientY,
      vx: Math.cos(theta) * spd,
      vy: Math.sin(theta) * spd - 0.8,
      size: 4.5 + Math.random() * 3.5,
      angle: Math.random() * Math.PI * 2,
      spin: (Math.random() - 0.5) * 0.14,
      alpha: 0.78,
      tint: pickFrom(tints),
    })
  }
  if (burstPetals.length > 42) burstPetals.splice(0, burstPetals.length - 42)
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
  window.addEventListener('pointerdown', onPointerDown, { passive: true })
  window.addEventListener('pointerleave', onPointerLeave)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onUnmounted(() => {
  stopLoop()
  window.removeEventListener('resize', resizeCanvas)
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerdown', onPointerDown)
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
      class="ambient-aura absolute -inset-12 transition-all duration-700"
      :class="[
        ui.effect !== 'off' ? 'ambient-aura-animated opacity-100' : 'opacity-75',
        ui.effect === 'acg' ? 'ambient-aura-acg' : '',
      ]"
    />
    <div v-if="ui.effect !== 'off'" class="absolute inset-0 overflow-hidden">
      <div class="ambient-orb ambient-orb-1" />
      <div class="ambient-orb ambient-orb-2" />
      <div class="ambient-orb ambient-orb-3" />
    </div>
    <div v-if="ui.effect === 'acg'" class="acg-sunbeams" />
    <div class="ambient-grain absolute inset-0" />
    <canvas
      v-show="ui.effect !== 'off'"
      ref="canvasRef"
      class="absolute inset-0 h-full w-full"
    />
  </div>
</template>
