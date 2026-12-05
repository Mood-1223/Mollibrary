const SECRET_QUERY_PARAM = /(?:api.?key|access.?key|subscription.?key|token|secret|password|credential|authorization|signature|^key$|^sig$)/i

/** Strip URL credentials and secret query fields before writing endpoint settings to disk. */
export function sanitizeApiBaseForBackup(value: string): string {
  const raw = value.trim()
  if (!raw) return ''
  try {
    const url = new URL(raw)
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return ''
    url.username = ''
    url.password = ''
    url.hash = ''
    for (const key of [...url.searchParams.keys()]) {
      if (SECRET_QUERY_PARAM.test(key.replace(/[-_]/g, ''))) url.searchParams.delete(key)
    }
    return url.toString()
  } catch {
    // Unknown URL forms may contain credentials in places we cannot safely parse.
    return ''
  }
}
