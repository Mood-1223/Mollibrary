// @vitest-environment happy-dom
import { beforeEach, describe, expect, it } from 'vitest'
import {
  AUTO_JOB_STORAGE_KEY, clearAutoJobRecord, generateAutoJobId, isValidAutoJobId,
  readAutoJobRecord, writeAutoJobRecord,
} from '../src/lib/auto-job-record'

beforeEach(() => {
  localStorage.clear()
})

describe('generateAutoJobId', () => {
  it('returns 32 lowercase hex characters from crypto.getRandomValues', () => {
    const id = generateAutoJobId()
    expect(id).toMatch(/^[0-9a-f]{32}$/)
    expect(isValidAutoJobId(id)).toBe(true)
  })

  it('generates distinct ids', () => {
    const seen = new Set(Array.from({ length: 32 }, () => generateAutoJobId()))
    expect(seen.size).toBe(32)
  })

  it('rejects non-hex or wrong-length values', () => {
    expect(isValidAutoJobId('ABCDEF0123456789ABCDEF0123456789')).toBe(false)
    expect(isValidAutoJobId('abc123')).toBe(false)
    expect(isValidAutoJobId(123)).toBe(false)
  })
})

describe('readAutoJobRecord / writeAutoJobRecord', () => {
  it('round-trips the JSON record with submit time', () => {
    writeAutoJobRecord({ jobId: 'a'.repeat(32), submittedAt: 1_700_000_000_000 })
    expect(readAutoJobRecord()).toEqual({ jobId: 'a'.repeat(32), submittedAt: 1_700_000_000_000 })
  })

  it('accepts a 32-hex plain string as a legacy record too', () => {
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, 'b'.repeat(32))
    expect(readAutoJobRecord()).toEqual({ jobId: 'b'.repeat(32), submittedAt: null })
  })

  it('treats a JSON record with unknown submit time as legacy', () => {
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, JSON.stringify({ job_id: 'c'.repeat(32) }))
    expect(readAutoJobRecord()).toEqual({ jobId: 'c'.repeat(32), submittedAt: null })
  })

  it('returns null for missing, corrupt, or invalid records', () => {
    expect(readAutoJobRecord()).toBeNull()
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, 'invalid-id')
    expect(readAutoJobRecord()).toBeNull()
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, '{not json')
    expect(readAutoJobRecord()).toBeNull()
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, JSON.stringify({ job_id: 'nope' }))
    expect(readAutoJobRecord()).toBeNull()
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, JSON.stringify({ job_id: 'd'.repeat(32), submitted_at: 'recent' }))
    expect(readAutoJobRecord()).toEqual({ jobId: 'd'.repeat(32), submittedAt: null })
  })

  it('clear removes the record', () => {
    writeAutoJobRecord({ jobId: 'e'.repeat(32), submittedAt: 1 })
    clearAutoJobRecord()
    expect(readAutoJobRecord()).toBeNull()
  })

  it('never stores book metadata or credentials', () => {
    writeAutoJobRecord({ jobId: 'f'.repeat(32), submittedAt: 5 })
    const raw = localStorage.getItem(AUTO_JOB_STORAGE_KEY)!
    expect(JSON.parse(raw)).toEqual({ job_id: 'f'.repeat(32), submitted_at: 5 })
    expect(Object.keys(localStorage)).toEqual([AUTO_JOB_STORAGE_KEY])
  })
})
