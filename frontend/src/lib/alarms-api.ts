/**
 * The alarm routes of the DAQ server (routes/notifications.py): the alarms
 * and their states, the mute, the rule builder's options and preview, and
 * the e-mail, webhook and routing settings. The types and the words are in
 * lib/alarm-rules.ts.
 */
import api from '@/lib/api'
import type {
  Alarm, BuilderRule, MuteState, QuietHours, RuleOptions, RulePreview, Severity, TransportHealth,
} from '@/lib/alarm-rules'

export interface AlarmSummary {
  active: Alarm[]
  counts: Record<Severity, number>
  unacknowledged: number
  mute: MuteState | null
  failing_transports: string[]
}

export interface AlarmList {
  active: Alarm[]
  history: Alarm[]
  mute: MuteState | null
  health: Record<string, TransportHealth>
  ready: Record<string, boolean>
  labels: Record<string, string>
  failure_threshold: number
  watching: boolean
}

export interface TransportRoute {
  severities: Severity[]
  quiet: QuietHours
  max_per_hour: number
}

export interface DeliveryInfo {
  routing: { transports: Record<string, TransportRoute>; logbook: boolean; failure_threshold: number }
  health: Record<string, TransportHealth>
  ready: Record<string, boolean>
  mute: MuteState | null
  labels: Record<string, string>
  webhook_formats: string[]
  signature_header: string
}

export interface EmailSettings {
  enabled: boolean
  configured: boolean
  host: string
  port: number
  security: 'starttls' | 'ssl' | 'none'
  verify_certificate: boolean
  username: string
  /** Masked by the server: only whether one is set. */
  password: string
  sender: string
  recipients: Record<Severity, string[]>
}

export interface WebhookEndpoint {
  id?: string
  name: string
  url: string
  /** The address is hidden from who may not change it. */
  url_hidden?: boolean
  format: string
  enabled: boolean
  secret_mode: 'none' | 'header' | 'hmac'
  header_name: string
  secret_set?: boolean
  /** Only ever sent, never received. */
  secret?: string
  clear_secret?: boolean
  severities: Severity[]
}

export interface WebhookSettings {
  enabled: boolean
  configured: boolean
  endpoints: WebhookEndpoint[]
}

export type TestResult = { success: boolean; message: string }

export const getAlarmSummary = () =>
  api.get('/notifications/alarms/summary').then(res => res.data as AlarmSummary)

export const getAlarms = (limit = 100) =>
  api.get('/notifications/alarms', { params: { limit } }).then(res => res.data as AlarmList)

export const acknowledgeAlarm = (id: string, comment = '') =>
  api.post(`/notifications/alarms/${encodeURIComponent(id)}/acknowledge`, { comment })
    .then(res => res.data as { alarm: Alarm })

export const muteAlarms = (body: { minutes?: number; until_run_end?: boolean; reason?: string }) =>
  api.post('/notifications/mute', body).then(res => res.data as { mute: MuteState })

export const unmuteAlarms = () =>
  api.post('/notifications/unmute', {}).then(res => res.data as { mute: null })

export const getRuleOptions = () =>
  api.get('/notifications/rules/options').then(res => res.data as RuleOptions)

export const previewRule = (rule: BuilderRule, hours = 24) =>
  api.post('/notifications/rules/preview', { ...rule, hours }).then(res => res.data as RulePreview)

export const getDelivery = () =>
  api.get('/notifications/delivery').then(res => res.data as DeliveryInfo)

export const setRouting = (body: { transports?: Record<string, Partial<TransportRoute>>; logbook?: boolean }) =>
  api.post('/notifications/routing', body).then(res => res.data as { routing: DeliveryInfo['routing'] })

export const getAlarmTransports = () =>
  api.get('/notifications/transports').then(res => res.data as { email: EmailSettings; webhook: WebhookSettings })

export const setEmailTransport = (settings: Partial<Omit<EmailSettings, 'recipients'>> & {
  recipients?: Partial<Record<Severity, string[]>>; clear_password?: boolean
}) => api.post('/notifications/transports/email', settings).then(res => res.data as { settings: EmailSettings })

export const setWebhookTransport = (settings: { enabled?: boolean; endpoints?: WebhookEndpoint[] }) =>
  api.post('/notifications/transports/webhook', settings).then(res => res.data as { settings: WebhookSettings })

export const testEmail = (to?: string) =>
  api.post('/notifications/transports/email/test', to ? { to } : {}).then(res => res.data as TestResult)

export const testWebhook = (endpoint?: string) =>
  api.post('/notifications/transports/webhook/test', endpoint ? { endpoint } : {}).then(res => res.data as TestResult)

/** What the server said was wrong, whichever of its two names it used. */
export function serverMessage(error: unknown, fallback: string): string {
  const data = (error as { response?: { data?: { message?: string; error?: string } } })?.response?.data
  return data?.message ?? data?.error ?? fallback
}
