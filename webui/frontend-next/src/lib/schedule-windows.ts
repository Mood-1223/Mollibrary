export interface ScheduleWindow {
  start: string
  end: string
}

export const WEEKDAY_VALUES = [1, 2, 3, 4, 5, 6, 7]

const TIME_PATTERN = /^([01]\d|2[0-3]):[0-5]\d$/

export const WEEK_MINUTES = 7 * 1440

export function isValidTime(value: string): boolean {
  return TIME_PATTERN.test(value)
}

export function toMinutes(hm: string): number {
  const [h, m] = hm.split(':').map(Number)
  return h! * 60 + m!
}

export function windowDurationMinutes(start: string, end: string): number {
  if (!isValidTime(start) || !isValidTime(end)) return 0
  return (toMinutes(end) - toMinutes(start) + 1440) % 1440
}

export function formatDuration(minutes: number): string {
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return rest ? `${hours}h ${rest}m` : `${hours}h`
}

/**
 * 服务端同一规则的前端镜像：每个 (星期, 窗口) 展开为一周循环里的半开区间，
 * 跨午夜窗口长度取模回绕；周日窗口溢出到周一的部分经 ±一周平移比较。
 */
export function findWindowOverlap(windows: ScheduleWindow[], weekdays: number[]): boolean {
  const spans: Array<[number, number]> = []
  for (const { start, end } of windows) {
    if (!isValidTime(start) || !isValidTime(end)) return false
    const s = toMinutes(start)
    const e = toMinutes(end)
    const length = (e - s + 1440) % 1440
    if (length === 0) return false
    for (const wd of weekdays) {
      spans.push([(wd - 1) * 1440 + s, length])
    }
  }
  for (let i = 0; i < spans.length; i++) {
    for (let j = i + 1; j < spans.length; j++) {
      const [aStart, aLen] = spans[i]!
      const [bStart, bLen] = spans[j]!
      for (const shift of [-WEEK_MINUTES, 0, WEEK_MINUTES]) {
        const bShift = bStart + shift
        if (aStart < bShift + bLen && bShift < aStart + aLen) return true
      }
    }
  }
  return false
}

export type ScheduleDraftError =
  | 'schedule.noWeekday'
  | 'schedule.windowRequired'
  | 'schedule.invalidWindow'
  | 'schedule.windowOverlap'

/** 返回 i18n 键；null 表示表单可提交。 */
export function validateScheduleDraft(
  weekdays: number[],
  windows: ScheduleWindow[],
): ScheduleDraftError | null {
  if (!weekdays.length) return 'schedule.noWeekday'
  if (!windows.length) return 'schedule.windowRequired'
  if (windows.some(({ start, end }) => !isValidTime(start) || !isValidTime(end) || start === end)) {
    return 'schedule.invalidWindow'
  }
  if (findWindowOverlap(windows, weekdays)) return 'schedule.windowOverlap'
  return null
}
