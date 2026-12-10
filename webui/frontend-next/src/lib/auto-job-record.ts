/**
 * 全自动合并任务的本机任务记录：32 位小写十六进制 job_id + 提交时间。
 *
 * - job_id 在发起 start 请求前由客户端用 crypto.getRandomValues 生成
 *   （ getRandomValues 在 Tailscale 的 HTTP 明文环境下同样可用），
 *   通过 start payload 的可选 job_id 交给后端做幂等。
 * - 记录在发请求前先落盘，超时/响应丢失后仍能按同一 ID 续查。
 * - 旧版本存的是纯字符串 ID（无提交时间），读取时按提交时间未知处理。
 * - 记录只含任务号与提交时间，不放书籍元数据或密钥。
 */
export const AUTO_JOB_STORAGE_KEY = 'mollibrary.auto-merge.job'

/** 打开/刷新后按已知提交时间给 404 的宽限期；旧格式记录从首次 404 起算。 */
export const AUTO_JOB_NOT_FOUND_GRACE_MS = 60_000

export interface AutoJobRecord {
  jobId: string
  /** 提交时间（epoch 毫秒）；旧格式记录或未知时为 null。 */
  submittedAt: number | null
}

const HEX = '0123456789abcdef'

export function generateAutoJobId(): string {
  const view = new Uint8Array(16)
  window.crypto.getRandomValues(view)
  let out = ''
  for (const byte of view) {
    out += HEX[(byte >> 4) & 0x0f]
    out += HEX[byte & 0x0f]
  }
  return out
}

export function isValidAutoJobId(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{32}$/.test(value)
}

export function readAutoJobRecord(): AutoJobRecord | null {
  try {
    const raw = localStorage.getItem(AUTO_JOB_STORAGE_KEY)
    if (!raw) return null
    if (isValidAutoJobId(raw)) return { jobId: raw, submittedAt: null }
    const data = JSON.parse(raw) as { job_id?: unknown; submitted_at?: unknown }
    if (!isValidAutoJobId(data.job_id)) return null
    const submittedAt = typeof data.submitted_at === 'number' && Number.isFinite(data.submitted_at)
      ? data.submitted_at
      : null
    return { jobId: data.job_id, submittedAt }
  } catch {
    return null
  }
}

export function writeAutoJobRecord(record: AutoJobRecord): void {
  try {
    localStorage.setItem(AUTO_JOB_STORAGE_KEY, JSON.stringify({
      job_id: record.jobId,
      submitted_at: record.submittedAt,
    }))
  } catch {
    /* localStorage 不可用时只影响刷新恢复，不阻塞任务 */
  }
}

export function clearAutoJobRecord(): void {
  try {
    localStorage.removeItem(AUTO_JOB_STORAGE_KEY)
  } catch {
    /* 忽略 */
  }
}
