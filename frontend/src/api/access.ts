/** 认证后的人员、值班身份与科研项目共享一个生命周期。令牌不进入响应式状态。 */
import { computed, ref, shallowRef, watch } from 'vue'
import type { AxiosInstance, AxiosRequestConfig } from 'axios'
import { operatorSeat, OPERATOR_HEADER } from './operatorSeat'
import { authRejected, registerAccess, serviceToken, tokenHeaders } from './serviceToken'

export interface ProjectGrant {
  project_id: string
  name: string
  can_start: boolean
  can_export: boolean
  revision: string
}
interface AccessProfile {
  enforced: boolean
  operator_id: string | null
  person_id: string | null
  revision?: string
  research_unavailable?: boolean
  duty_role: 'duty' | 'lead' | 'admin' | null
  projects: ProjectGrant[]
}

const profile = shallowRef<AccessProfile | null>(null)
const selection = ref('')
const ready = ref(false)
const started = ref(false)
const identity = ref(0)
let key = ''
let applying = false
let lifetime = new AbortController()
let probe: AbortController | undefined

export const accessRevision = computed(() => identity.value)
export const accessProfile = computed(() => profile.value)
export const checkingAccess = computed(() => started.value && !ready.value)
export const accessError = ref('')
export const enforced = computed(() => started.value && profile.value?.enforced !== false)
export const project = computed(() => profile.value?.projects.find(p => p.project_id === selection.value))
export const isDuty = computed(() => !enforced.value || !!(profile.value?.duty_role && !selection.value))
export const canChat = computed(() => isDuty.value || !!project.value)
export const canStart = computed(() => !enforced.value || !!project.value?.can_start)
export const canExport = computed(() => !enforced.value || !!project.value?.can_export)
export const account = computed(() => enforced.value ? profile.value?.operator_id || '' : operatorSeat.value)

export function accessSignal() { return lifetime.signal }

function clearPrivateStorage() {
  try {
    localStorage.removeItem('aegis.operatorSeat')
    localStorage.removeItem('aegis.hazard.run_ids')
    sessionStorage.removeItem('aegis.assistant.session.v1')
    for (const k of Object.keys(sessionStorage)) if (k.startsWith('aegis.review.draft.')) sessionStorage.removeItem(k)
  } catch { /* 浏览器禁用了存储 */ }
}

function replace(next: AccessProfile | null, token = '', projectId = '') {
  const restricted = profile.value?.enforced || next?.enforced || !!key
  applying = true
  try {
    lifetime.abort()
    lifetime = new AbortController()
    key = token
    profile.value = next
    selection.value = projectId
    if (restricted) {
      clearPrivateStorage()
      operatorSeat.value = next?.duty_role && !projectId ? next.operator_id || '' : ''
    }
    identity.value++
  } finally { applying = false }
}

function decode(raw: AccessProfile, operator: string): AccessProfile {
  if (raw?.enforced === false && !operator) {
    return { enforced: false, projects: [], operator_id: null, person_id: null, duty_role: null }
  }
  if (raw?.enforced !== true || !Array.isArray(raw.projects) || raw.projects.some(p =>
    !p || typeof p.project_id !== 'string' || !p.project_id || typeof p.name !== 'string' ||
    typeof p.revision !== 'string' || typeof p.can_start !== 'boolean' || typeof p.can_export !== 'boolean') ||
    new Set(raw.projects.map(p => p.project_id)).size !== raw.projects.length ||
    ![null, 'duty', 'lead', 'admin'].includes(raw.duty_role) ||
    (operator ? raw.operator_id !== operator || typeof raw.person_id !== 'string' || !raw.person_id :
      !!raw.operator_id || !!raw.person_id || raw.projects.length || raw.duty_role)) {
    throw new Error('身份信息不完整，请重新验证。')
  }
  return raw
}

export function leaveAccess(message = '') {
  probe?.abort()
  probe = undefined
  replace(null)
  accessError.value = message
  ready.value = true
}

async function readProfile(operator: string, token: string, login: boolean) {
  probe?.abort()
  const ctl = probe = new AbortController()
  const timer = window.setTimeout(() => ctl.abort(), 10000)
  try {
    const response = await fetch('/api/v1/access/me', {
      cache: 'no-store', redirect: 'error', signal: ctl.signal,
      headers: { ...tokenHeaders(), ...(operator && token ? { [OPERATOR_HEADER]: operator, 'X-Aegis-Operator-Key': token } : {}) },
    })
    const body = await response.json()
    if (probe !== ctl) return
    ctl.signal.throwIfAborted()
    if (!response.ok && body?.detail?.code === 'E_UNAUTHORIZED') authRejected.value = true
    if (!response.ok) throw new Error()
    const next = decode(body, operator)
    if (!login && key && profile.value?.person_id !== next.person_id) throw new Error()
    const retained = next.projects.find(p => p.project_id === selection.value)
    const current = project.value
    const changed = login || !profile.value || next.enforced !== profile.value.enforced ||
      next.duty_role !== profile.value.duty_role || next.revision !== profile.value.revision ||
      current?.revision !== retained?.revision ||
      current?.can_start !== retained?.can_start || current?.can_export !== retained?.can_export
    if (current && !retained) {
      // 人员认证仍有效。只撤下失权范围，保留其余授权，并且不替用户选另一个项目。
      replace(next, token)
      accessError.value = '原项目权限已失效，已清除相关会话和研究结果。'
      return
    }
    if (changed) replace(next, token, retained?.project_id)
    else profile.value = next
    accessError.value = ''
  } catch {
    if (probe === ctl) {
      leaveAccess(authRejected.value ? '请先在服务令牌设置中核对平台令牌。'
        : login ? '验证失败，请核对个人编号及令牌。' : '无法核实当前权限，请重新登录或重试。')
    }
  } finally {
    clearTimeout(timer)
    if (probe === ctl) {
      probe = undefined
      ready.value = true
    }
  }
}

export async function loginAccess(operator: string, token: string) {
  if (!operator.trim() || !token.trim()) return
  started.value = true
  return readProfile(operator.trim(), token.trim(), true)
}

export async function refreshAccess() {
  if (!started.value || probe) return
  const operator = key ? profile.value?.operator_id || '' : ''
  return readProfile(operator, key, false)
}

export function selectProject(id: string) {
  const active = profile.value
  if (!active || !key || (id ? !active.projects.some(p => p.project_id === id) : !active.duty_role)) return
  if (id !== selection.value) {
    probe?.abort()
    probe = undefined
    replace(active, key, id)
    accessError.value = ''
    void refreshAccess()
  }
}

/** A handoff may dispatch a read immediately, so verify both memberships first.
 * The caller must still be in the same turn when the fresh response arrives. */
export async function switchForRead(id: string, revision: string, stillReady: () => boolean) {
  const before = accessSignal()
  const actor = profile.value
  if (!key || !actor?.operator_id || !actor.enforced || id === selection.value) return false
  await readProfile(actor.operator_id, key, false)
  const next = profile.value
  if (!next || !revision || before.aborted || !stillReady() ||
    next.person_id !== actor.person_id || next.operator_id !== actor.operator_id) return false
  if (id ? next.projects.find(p => p.project_id === id)?.revision !== revision :
    (!next.duty_role || next.revision !== revision)) return false
  replace(next, key, id)
  return true
}

export function startAccess() {
  started.value = true
  registerAccess({
    bind(path) {
      if (!enforced.value || !path.startsWith('/api/v1/')) return
      const headers = accessHeaders(path)
      if (!headers[OPERATOR_HEADER]) throw new Error('当前身份无权访问此功能。')
      return { headers, signal: lifetime.signal }
    },
    reject: rejectAccess,
  })
  const sync = () => { if (document.visibilityState !== 'hidden') void refreshAccess() }
  const periodic = window.setInterval(() => { if (key) sync() }, 15000)
  const onVisibility = () => { if (key) sync() }
  const stop = watch([operatorSeat, serviceToken], ([, token], [, old]) => {
    if (applying || (!enforced.value && token === old)) return
    leaveAccess()
    void refreshAccess()
  }, { flush: 'sync' })
  window.addEventListener('focus', onVisibility)
  window.addEventListener('pageshow', onVisibility)
  window.addEventListener('online', sync)
  document.addEventListener('visibilitychange', onVisibility)
  void refreshAccess()
  return () => {
    registerAccess()
    stop()
    window.clearInterval(periodic)
    window.removeEventListener('focus', onVisibility)
    window.removeEventListener('pageshow', onVisibility)
    window.removeEventListener('online', sync)
    document.removeEventListener('visibilitychange', onVisibility)
    leaveAccess()
    started.value = false
    ready.value = false
  }
}

/** 同源业务接口带个人凭证，只有项目内的助手和科研接口带项目。 */
export function accessHeaders(url: string): Record<string, string> {
  if (!key || !profile.value?.operator_id || !url.startsWith('/api/v1/') || url.includes('\\')) return {}
  const path = new URL(url, location.origin).pathname
  if (!path.startsWith('/api/v1/') || path.startsWith('/api/v1/access/')) return {}
  const assistant = path.startsWith('/api/v1/assistant/')
  const research = path.startsWith('/api/v1/hazards/')
  if (!canChat.value || (research && !project.value) || (!research && !assistant && !isDuty.value)) return {}
  return {
    [OPERATOR_HEADER]: profile.value.operator_id,
    'X-Aegis-Operator-Key': key,
    ...(project.value ? { 'X-Aegis-Project': project.value.project_id } : {}),
  }
}

/** 在派发时绑定作用域，不在异步 axios 拦截器中读取下一位用户的凭据。 */
export function researchConfig(config: AxiosRequestConfig): AxiosRequestConfig {
  if (!enforced.value) return config
  if (!project.value) throw new Error('请先登录并选择研究项目。')
  return {
    ...config, headers: { ...accessHeaders(config.url || '') },
    signal: config.signal ? AbortSignal.any([lifetime.signal, config.signal as AbortSignal]) : lifetime.signal,
  }
}

export function rejectAccess(status: number, signal?: AbortSignal) {
  if (signal?.aborted || !enforced.value || !key) return
  if (status === 401) leaveAccess('个人凭证失效，请重新登录。')
  else if (status === 403) void refreshAccess()
}

export async function researchRequest<T>(http: AxiosInstance, config: AxiosRequestConfig) {
  const signal = accessSignal()
  try {
    const response = await http.request<T>(researchConfig(config))
    signal.throwIfAborted()
    return response
  } catch (err) {
    rejectAccess((err as { response?: {status?: number} })?.response?.status || 0, signal)
    throw err
  }
}
