/**
 * Reading the audit trail from the DAQ server (routes/audit.py).
 * The types and the query are in lib/audit.ts.
 */
import api from '@/lib/api'
import {
  auditQuery, downloadName,
  type AuditFilters, type AuditPage, type AuditScope,
} from '@/lib/audit'

/** One page of entries, newest first. `cursor` (from the page before) gives the older ones. */
export const getAudit = (scope: AuditScope, filters: AuditFilters,
                         extra: { run?: number; limit?: number; cursor?: string | null } = {}) =>
  api.get(scope === 'installation' ? '/audit/installation' : '/audit',
          { params: auditQuery(filters, extra) })
    .then(res => res.data as AuditPage)

/** Everything the filters match, as a CSV file handed to the browser to save. */
export async function exportAudit(scope: AuditScope, filters: AuditFilters,
                                  extra: { run?: number } = {}): Promise<string> {
  const res = await api.get('/audit/export', {
    params: auditQuery(filters, { ...extra, scope }), responseType: 'blob',
  })
  const name = downloadName(res.headers?.['content-disposition'], `audit-${scope}.csv`)
  const url = URL.createObjectURL(res.data as Blob)
  try {
    const link = document.createElement('a')
    link.href = url
    link.download = name
    document.body.appendChild(link)
    link.click()
    link.remove()
  } finally {
    // After the click has been taken up: revoking at once cancels it in Safari.
    setTimeout(() => URL.revokeObjectURL(url), 10_000)
  }
  return name
}
