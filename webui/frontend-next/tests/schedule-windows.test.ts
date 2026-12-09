import { describe, expect, it } from 'vitest'
import {
  WEEKDAY_VALUES,
  findWindowOverlap,
  formatDuration,
  isValidTime,
  toMinutes,
  validateScheduleDraft,
  windowDurationMinutes,
} from '../src/lib/schedule-windows'

describe('isValidTime / toMinutes', () => {
  it('accepts HH:MM 24-hour strings only', () => {
    for (const good of ['00:00', '08:05', '23:59']) expect(isValidTime(good)).toBe(true)
    for (const bad of ['24:00', '7:30', 'ab:cd', '12:60', '', '08:05:00']) {
      expect(isValidTime(bad)).toBe(false)
    }
  })

  it('converts to minutes of day', () => {
    expect(toMinutes('00:00')).toBe(0)
    expect(toMinutes('23:00')).toBe(1380)
    expect(toMinutes('07:00')).toBe(420)
  })
})

describe('windowDurationMinutes', () => {
  it('measures same-day windows', () => {
    expect(windowDurationMinutes('08:00', '10:00')).toBe(120)
  })

  it('wraps overnight windows past midnight', () => {
    expect(windowDurationMinutes('23:00', '07:00')).toBe(480)
    expect(windowDurationMinutes('22:00', '02:00')).toBe(240)
  })
})

describe('formatDuration', () => {
  it('formats hours and minutes', () => {
    expect(formatDuration(480)).toBe('8h')
    expect(formatDuration(375)).toBe('6h 15m')
  })
})

describe('findWindowOverlap', () => {
  it('rejects overlapping same-day windows', () => {
    expect(findWindowOverlap([{ start: '08:00', end: '10:00' }, { start: '09:30', end: '11:00' }], [1])).toBe(true)
  })

  it('allows adjacent same-day windows', () => {
    expect(findWindowOverlap([{ start: '08:00', end: '10:00' }, { start: '10:00', end: '12:00' }], [1])).toBe(false)
  })

  it('rejects windows overlapping inside midnight spillover', () => {
    expect(findWindowOverlap([{ start: '22:00', end: '02:00' }, { start: '23:30', end: '01:30' }], [1])).toBe(true)
  })

  it('allows same-weekday windows in disjoint phases', () => {
    // 周一 01:00–03:00 与周一 22:00–次日 02:00 在真实时间轴上不相交
    expect(findWindowOverlap([{ start: '22:00', end: '02:00' }, { start: '01:00', end: '03:00' }], [1])).toBe(false)
  })

  it('rejects spillover colliding with the next weekday window', () => {
    expect(findWindowOverlap([{ start: '22:00', end: '02:00' }, { start: '01:00', end: '03:00' }], [1, 2])).toBe(true)
  })

  it('allows adjacent overnight windows', () => {
    expect(findWindowOverlap([{ start: '22:00', end: '02:00' }, { start: '02:00', end: '04:00' }], [1])).toBe(false)
  })

  it('rejects Sunday windows wrapping into Monday', () => {
    expect(findWindowOverlap(
      [{ start: '23:00', end: '01:00' }, { start: '00:30', end: '02:00' }],
      [7, 1],
    )).toBe(true)
  })

  it('allows adjacent Sunday-to-Monday wraparound', () => {
    expect(findWindowOverlap(
      [{ start: '23:00', end: '01:00' }, { start: '01:00', end: '03:00' }],
      [7, 1],
    )).toBe(false)
  })

  it('allows one window spanning disjoint weekdays', () => {
    expect(findWindowOverlap([{ start: '08:00', end: '12:00' }], [1, 4])).toBe(false)
  })

  it('flags duplicate windows on a shared weekday', () => {
    expect(findWindowOverlap([{ start: '08:00', end: '12:00' }, { start: '08:00', end: '12:00' }], [1, 4])).toBe(true)
  })
})

describe('validateScheduleDraft', () => {
  const validWindow = { start: '23:00', end: '07:00' }

  it('accepts a complete draft', () => {
    expect(validateScheduleDraft([1, 3, 5], [validWindow])).toBeNull()
    expect(validateScheduleDraft([...WEEKDAY_VALUES], [
      { start: '08:00', end: '10:00' }, { start: '12:00', end: '14:00' },
    ])).toBeNull()
  })

  it('requires at least one weekday', () => {
    expect(validateScheduleDraft([], [validWindow])).toBe('schedule.noWeekday')
  })

  it('requires at least one window', () => {
    expect(validateScheduleDraft([1], [])).toBe('schedule.windowRequired')
  })

  it('rejects invalid or equal bounds', () => {
    expect(validateScheduleDraft([1], [{ start: '24:00', end: '09:00' }])).toBe('schedule.invalidWindow')
    expect(validateScheduleDraft([1], [{ start: '08:00', end: '08:00' }])).toBe('schedule.invalidWindow')
    expect(validateScheduleDraft([1], [validWindow, { start: 'bad', end: '09:00' }])).toBe('schedule.invalidWindow')
  })

  it('rejects overlapping drafts', () => {
    expect(validateScheduleDraft([7, 1], [
      { start: '23:00', end: '01:00' }, { start: '00:30', end: '02:00' },
    ])).toBe('schedule.windowOverlap')
  })
})
