<script setup lang="ts">
import { accessProfile, enforced } from '@/api/access'
import { vGlide } from '@/utils/tabGlide'
/**
 * AlertStack —— 助手面板顶部的「在案告警」区。
 *
 * 数据真源是台账（`useAlerts` 里已写明两条来源的分工），这里只负责呈现与处置：
 * - 每张卡：等级徽标（`--aeg-risk-text-*`，与风险瓦片墙同源）、标题/区域/时间、
 *   演练标识（演练必须看得见，不能和真实混排）；
 * - 三种处置：接手（duty）、转派（lead，inline 输入受理席位）、稍后（15 分钟）；
 * - 席位从本组件顶部一行选择（`operatorSeat`），写动作全站共用这一个来源。
 */

import { compactWarningTitle } from './assistantContext'
import { computed, onMounted, ref, useId, watch } from 'vue'

import type { AlertDto } from '@/api/alerts'
import { assistantIdentity, assistantKeyPresent, setAssistantKey, verifyAssistantKey } from '@/api/assistant'
import { clearOperatorSeat, lookupOperatorSeat, operatorSeat, setOperatorSeat } from '@/api/operatorSeat'
import { RISK_LABELS, type RiskLevel } from '@/api/types'
import { OVERVIEW_SOURCE_LABELS, type OverviewSource } from '@/api/overview'
import { alertSource, useAlerts } from '@/composables/useAlerts'
import RecipientPicker from '@/components/duty/RecipientPicker.vue'
import { useAssistantCapabilities } from '@/composables/useAssistantCapabilities'
import { formatOperatingTime } from '@/utils/clock'

const props = defineProps<{ warningId?: string; assistant?: boolean; selectedWarning?: string; desk?: boolean; readonly?: boolean }>()
const emit = defineEmits<{ ask: [question: string]; tasks: [warningId: string] }>()
const { capabilities } = useAssistantCapabilities()
const pendingOnly = defineModel<boolean>('pendingOnly', { default: false })
const { syncing, syncError, openCards, urgentCards, openCounts, urgentCounts, lastSyncAt, loadMore, atListLimit, paging, ensureWarning, refresh, ack, transfer, snooze, snoozeActive: isSnoozed, notices, noticeError, dismissNotice } =
  useAlerts()

const seatDraft = ref(operatorSeat.value)
const seatInputId = useId()
const seatInput = ref<HTMLInputElement | null>(null)
const seatProfile = ref<Awaited<ReturnType<typeof lookupOperatorSeat>> | null>(null)
const seatError = ref('')
const checkingSeat = ref(false)
const busyId = ref('')
const message = ref('')
const keyDraft = ref('')
const keyError = ref('')
const verifying = ref(false)
const transferTarget = ref('')
const transferringId = ref('')
let seatCheck = 0

const seatRoles = { duty: '值班员', lead: '值班长', admin: '管理员' }
const currentRole = computed(() => enforced.value ? accessProfile.value?.duty_role : seatProfile.value?.role)
const canTransfer = computed(() => currentRole.value === 'lead' || currentRole.value === 'admin')
const confirmedSeat = computed(() => {
  const profile = seatProfile.value
  if (!profile?.active || profile.operator_id !== operatorSeat.value || !profile.role) return ''
  const role = seatRoles[profile.role]
  return profile.display_name === role ? role : `${profile.display_name || profile.operator_id} · ${role}`
})

onMounted(() => {
  if (!props.desk) refresh()
  if (operatorSeat.value && !enforced.value) void checkSeat(operatorSeat.value)
})

watch(assistantIdentity, ({ seat }, previous) => {
  keyDraft.value = keyError.value = ''
  if (seat === previous.seat && previous.serviceRevision === assistantIdentity.value.serviceRevision) return
  ++seatCheck
  checkingSeat.value = false
  transferringId.value = transferTarget.value = ''
  seatDraft.value = seat
  message.value = seatError.value = ''
  if (seatProfile.value?.operator_id !== seat || previous.serviceRevision !== assistantIdentity.value.serviceRevision) {
    seatProfile.value = null
    if (seat && !enforced.value) void checkSeat(seat)
  }
})

async function validatePersonalKey(): Promise<void> {
  if (verifying.value || !confirmedSeat.value || seatDraft.value.trim() !== operatorSeat.value) return
  const identity = assistantIdentity.value
  verifying.value = true
  keyError.value = ''
  try {
    await verifyAssistantKey(keyDraft.value)
  } catch (error) {
    if (assistantIdentity.value === identity) keyError.value = error instanceof Error ? error.message : '认证失败，请重试。'
  } finally {
    keyDraft.value = ''
    verifying.value = false
  }
}

const levelLabel = (level: number): string => RISK_LABELS[(level as RiskLevel) in RISK_LABELS ? (level as RiskLevel) : 5]

function alertTitle(card: AlertDto): string {
  const title = compactWarningTitle(card.title?.trim() || '', card.region_code)
  const suffix = '（' + levelLabel(card.level) + '）'
  return (props.desk && title.endsWith(suffix) ? title.slice(0, -suffix.length) : title) || '区域预警'
}

function timeOf(card: { created_at: string }): string {
  return formatOperatingTime(card.created_at)
}

function canAct(): boolean {
  if (props.readonly) return false
  if (enforced.value) return !!currentRole.value && !!operatorSeat.value
  if (checkingSeat.value) return false
  if (confirmedSeat.value && seatDraft.value.trim() === operatorSeat.value) return true
  if (!seatError.value) seatError.value = '请在这里确认值班席位后再处置。'
  const settings = seatInput.value?.closest('details')
  if (settings) settings.open = true
  seatInput.value?.focus()
  return false
}

defineExpose({ canAct, canTransfer })

watch(() => props.warningId, () => {
  transferringId.value = transferTarget.value = message.value = ''
})

async function run(card: AlertDto, action: () => Promise<string>): Promise<void> {
  if (busyId.value !== '' || !canAct()) return
  busyId.value = card.alert_id || card.warning_id
  const identity = assistantIdentity.value
  try {
    const result = await action()
    if (identity === assistantIdentity.value && (!props.warningId || props.warningId === card.warning_id)) message.value = result
  } finally {
    busyId.value = ''
  }
}

const onAck = (card: AlertDto) => run(card, () => ack(card))
const onSnooze = (card: AlertDto) => run(card, () => snooze(card, 15))

function toggleTransfer(card: AlertDto): void {
  if (!canAct()) return
  transferringId.value = transferringId.value === card.alert_id ? '' : card.alert_id
  transferTarget.value = ''
  message.value = ''
}

async function confirmTransfer(card: AlertDto): Promise<void> {
  const target = transferTarget.value.trim()
  if (target === '') {
    message.value = '请输入受理席位编号。'
    return
  }
  await run(card, () => transfer(card, target))
  if (!message.value) transferringId.value = ''
}

async function checkSeat(seat: string, save = false): Promise<void> {
  if (save && !/^[a-zA-Z0-9_-]{4,32}$/.test(seat)) {
    seatError.value = seat ? '席位编号为 4–32 位字母、数字、连字符或下划线。' : '请输入已配置的值班席位编号。'
    seatInput.value?.focus()
    return
  }
  const check = ++seatCheck
  checkingSeat.value = true
  seatError.value = ''
  try {
    const profile = await lookupOperatorSeat(seat)
    if (check !== seatCheck) return
    if (seat && (profile.operator_id !== seat || !profile.active || !profile.role)) {
      if (seat === operatorSeat.value) seatProfile.value = null
      seatError.value = '这个席位不存在或已停用，请核对席位编号。'
      return
    }
    seatProfile.value = profile
    if (save) {
      setOperatorSeat(seat)
      seatDraft.value = seat
      refresh()
    }
  } catch (error) {
    if (check === seatCheck) seatError.value = error instanceof Error ? error.message : '暂时无法验证值班席位。'
  } finally {
    if (check === seatCheck) checkingSeat.value = false
  }
}

function leaveSeat(): void {
  clearOperatorSeat()
  refresh()
}

const listTitle = computed(() => pendingOnly.value ? '待确认告警' : '在案告警')
const source = defineModel<OverviewSource | ''>('source', { default: '' })
const activeCards = computed(() => {
  const active = pendingOnly.value ? urgentCards.value : openCards.value
  return props.warningId ? active.filter((card) => card.warning_id === props.warningId) : active
})
const finding = ref(false)
watch([() => props.warningId, lastSyncAt], async ([id], _, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  finding.value = Boolean(id)
  if (id) await ensureWarning(id)
  if (active) finding.value = false
}, { immediate: true })
const groups = computed(() => (Object.keys(OVERVIEW_SOURCE_LABELS) as OverviewSource[]).map(key => ({
  key, label: OVERVIEW_SOURCE_LABELS[key],
  count: props.warningId ? activeCards.value.filter(card => alertSource(card) === key).length
    : (pendingOnly.value ? urgentCounts : openCounts).value[key] ?? 0,
})).filter(group => group.count))
const allCount = computed(() => groups.value.reduce((n, group) => n + group.count, 0))
const shownCount = computed(() => source.value ? groups.value.find(g => g.key === source.value)?.count ?? 0 : allCount.value)
watch([pendingOnly, () => props.warningId], () => { source.value = '' })
watch(groups, list => {
  if (!list.some(group => group.key === source.value)) source.value = ''
})
const shown = computed(() => source.value
  ? activeCards.value.filter(card => alertSource(card) === source.value)
  : activeCards.value)
const drillsOnly = computed(() => source.value === 'drill' || (groups.value.length === 1 && groups.value[0].key === 'drill'))
</script>

<template>
  <section class="alerts" :aria-label="listTitle" tabindex="-1" data-testid="alert-stack">
    <header v-if="!desk" class="alerts__bar">
      <span class="alerts__title">{{ listTitle }}</span>
      <span v-if="shownCount" class="alerts__count" :class="{ 'is-drill': drillsOnly }" :aria-label="`${shownCount} 条${listTitle}`">{{ shownCount }}</span>
      <span v-if="syncing" class="alerts__sync">同步中…</span>
      <span v-else-if="syncError" class="alerts__sync alerts__sync--bad">{{ syncError }}</span>
      <button class="alerts__refresh" type="button" data-testid="alert-refresh" :disabled="syncing" @click="refresh()">刷新</button>
      <button v-if="pendingOnly" class="alerts__refresh" type="button" @click="pendingOnly = false">全部在案</button>
      <slot name="size" />
    </header>
    <div v-if="assistant && groups.length > 1" v-glide class="alerts__filters" role="group" aria-label="按来源查看告警">
      <button type="button" :aria-pressed="!source" @click="source = ''">全部 {{ allCount }}</button>
      <button v-for="group in groups" :key="group.key" type="button" :aria-pressed="source === group.key"
        @click="source = group.key">{{ group.label }} {{ group.count }}</button>
    </div>

    <component v-if="!enforced" :is="assistant || desk ? 'details' : 'div'" class="seat-settings">
      <summary v-if="assistant || desk" data-testid="seat-settings">
        {{ confirmedSeat ? '值班席位 · ' + confirmedSeat : '设置值班席位' }}
        <span>{{ seatError || keyError ? '请检查设置' : confirmedSeat ? '更换或退出' : '查询免填，处置前确认' }}</span>
      </summary>
      <div class="alerts__seat" :aria-busy="checkingSeat">
        <form class="alerts__seat-form" @submit.prevent="checkSeat(seatDraft.trim(), true)">
          <label class="alerts__seat-label" :for="seatInputId">值班席位</label>
          <input
            :id="seatInputId"
            ref="seatInput"
            v-model="seatDraft"
            class="alerts__seat-input"
            data-testid="alert-seat"
            placeholder="输入席位编号"
            autocomplete="off"
            spellcheck="false"
            maxlength="32"
            :disabled="checkingSeat || busyId !== ''"
            :aria-describedby="`${seatInputId}-status`"
          />
          <button
            class="alert__btn"
            :class="{ 'alert__btn--primary': !confirmedSeat || seatDraft.trim() !== operatorSeat }"
            type="submit"
            data-testid="alert-seat-confirm"
            :disabled="checkingSeat || busyId !== ''"
          >
            {{ checkingSeat ? '验证中' : confirmedSeat && seatDraft.trim() !== operatorSeat ? '切换席位' : '确认席位' }}
          </button>
        </form>
        <div :id="`${seatInputId}-status`" class="alerts__seat-status" aria-live="polite">
          <p v-if="confirmedSeat" class="alerts__seat-current" data-testid="alert-seat-current">当前使用 {{ confirmedSeat }}</p>
          <p v-if="seatError" class="alerts__message" data-testid="alert-seat-error">{{ seatError }}</p>
          <p v-else-if="!confirmedSeat" class="alerts__seat-help">查询可直接使用。接手告警或认领任务前请确认席位。</p>
          <button v-if="operatorSeat" class="alerts__seat-clear" type="button" :disabled="checkingSeat || busyId !== ''" @click="leaveSeat">
            退出席位
          </button>
        </div>
        <div v-if="assistant && (capabilities?.strong_auth || assistantKeyPresent)" class="alerts__key">
          <div v-if="assistantKeyPresent" class="alerts__seat-status">
            <span>{{ capabilities?.key_verified ? '个人令牌已验证' : '个人令牌待核验' }}</span>
            <button type="button" class="alerts__seat-clear" @click="setAssistantKey('')">清除令牌</button>
          </div>
          <form v-else-if="confirmedSeat && seatDraft.trim() === operatorSeat" class="alerts__seat-form" @submit.prevent="validatePersonalKey">
            <label class="alerts__seat-label" :for="seatInputId + '-key'">个人令牌</label>
            <input :id="seatInputId + '-key'" v-model="keyDraft" type="password" autocomplete="off"
              class="alerts__seat-input" placeholder="仅本次助手会话使用" data-testid="assistant-key" :disabled="verifying" />
            <button class="alert__btn" type="submit" :disabled="verifying || !keyDraft.trim()">{{ verifying ? '验证中' : '验证令牌' }}</button>
          </form>
          <p v-else class="alerts__seat-help">助手处置需先确认席位，再验证个人令牌。</p>
          <p v-if="keyError" class="alerts__message" role="alert">{{ keyError }}</p>
        </div>
      </div>
    </component>

    <p v-if="message" class="alerts__message" role="status" data-testid="alert-message">{{ message }}</p>
    <p v-if="noticeError" class="alerts__message" data-testid="notice-error">{{ noticeError }}</p>

    <ul v-if="notices.length" class="alerts__notices" data-testid="notice-list">
      <li v-for="notice in notices" :key="notice.id" class="alerts__notice">
        <span class="alerts__notice-kind">{{ notice.kind === 'group' ? '群发' : '值班长' }}</span>
        <span class="alerts__notice-text">{{ notice.message }}</span>
        <button type="button" class="alerts__notice-close" aria-label="关闭通知" @click="dismissNotice(notice.id)">×</button>
      </li>
    </ul>

    <ul class="alerts__list">
      <li
        v-for="card in shown"
        :key="card.warning_id"
        class="alert"
        :class="{ 'alert--drill': alertSource(card) === 'drill', 'alert--selected': card.warning_id === selectedWarning }"
        :aria-current="card.warning_id === selectedWarning ? 'true' : undefined"
        data-testid="alert-card"
      >
        <span class="alert__level" :style="{ color: alertSource(card) === 'drill' ? 'var(--aeg-color-text-secondary)' : `var(--aeg-risk-text-${card.level})` }">
          {{ levelLabel(card.level) }}
        </span>
        <div class="alert__body">
          <p class="alert__headline">
            <button v-if="assistant" type="button" class="alert__tasks" data-testid="alert-tasks"
              :aria-label="(card.title || card.region_code) + '，查看关联任务'" :title="(card.title || card.region_code) + ' · 查看关联任务'"
              @click="emit('tasks', card.warning_id)">{{ alertTitle(card) }} <span aria-hidden="true">↗</span></button>
            <strong v-else>{{ alertTitle(card) }}</strong>
            <span class="alert__flag" :class="{ 'alert__flag--muted': alertSource(card) !== 'drill' }">{{ OVERVIEW_SOURCE_LABELS[alertSource(card)] }}</span>
            <span v-if="card.status === 'escalated'" class="alert__flag">已升级</span>
            <span v-if="card.status === 'acked'" class="alert__flag alert__flag--muted">已接手</span>
            <span v-if="card.snooze_until && isSnoozed(card)" class="alert__flag alert__flag--muted">
              {{ formatOperatingTime(card.snooze_until).slice(11, 16) }} 再提醒
            </span>
          </p>
          <p class="alert__meta">
            <template v-if="card.region_code && !alertTitle(card).includes(card.region_code)">{{ card.region_code }} · </template>
            <time :datetime="card.created_at" title="北京时间">{{ timeOf(card) }}</time>
            <template v-if="card.assigned_to">｜ 处置 {{ card.assigned_to }}</template>
            <template v-if="card.ack_by && (!desk || card.ack_by !== card.assigned_to)">｜ 确认 {{ card.ack_by }}</template>
          </p>
          <p v-if="busyId === (card.alert_id || card.warning_id)" class="alert__busy">执行中…</p>

          <p v-if="desk && (readonly || !card.alert_id)" class="alert__meta">等待台账同步后可处置</p>
          <div v-else class="alert__actions">
            <button v-if="assistant && card.warning_id" type="button" class="alert__btn alert__btn--explain"
              data-testid="alert-explain" @click="emit('ask', '解释预警 ' + card.warning_id)">解读</button>
            <button
              v-if="card.status !== 'acked'"
              class="alert__btn alert__btn--primary"
              type="button"
              data-testid="alert-ack"
              :disabled="busyId !== ''"
              @click="onAck(card)"
            >
              {{ desk ? '接手告警' : '接手' }}
            </button>
            <button v-if="desk || enforced ? canTransfer : seatProfile?.role !== 'duty'" class="alert__btn" type="button" data-testid="alert-transfer" :disabled="busyId !== ''" @click="toggleTransfer(card)">
              转派
            </button>
            <button v-if="!desk || (card.status !== 'acked' && !isSnoozed(card))" class="alert__btn" type="button" data-testid="alert-snooze" :disabled="busyId !== ''" @click="onSnooze(card)">
              稍后 15 分
            </button>
          </div>
          <div v-if="!readonly && transferringId && transferringId === card.alert_id" class="alert__transfer">
            <RecipientPicker v-if="desk" v-model="transferTarget" @confirm="confirmTransfer(card)" />
            <input v-else v-model="transferTarget" class="alert__transfer-input" aria-label="受理席位编号" placeholder="受理席位编号" @keyup.enter="confirmTransfer(card)" />
            <button class="alert__btn alert__btn--primary" type="button" :disabled="busyId !== '' || (desk && !transferTarget)" @click="confirmTransfer(card)">确认转派</button>
          </div>
        </div>
      </li>
      <li v-if="!warningId && atListLimit && shown.length < shownCount" class="alerts__more">
        <button type="button" :disabled="paging || syncing" @click="loadMore">
          已显示 {{ shown.length }} / {{ shownCount }} 条 · {{ paging ? '加载中…' : '加载更多' }}
        </button>
      </li>
    </ul>
    <p v-if="finding" class="alerts__empty" role="status">正在读取指定告警…</p>
    <p v-else-if="shownCount === 0 && !syncing && !syncError" class="alerts__empty">
      {{ warningId ? '这条预警暂无在案告警。' : pendingOnly ? '当前没有待确认的红色或橙色告警。' : '当前没有在案告警。新预警发布后会自动出现在这里。' }}
    </p>
  </section>
</template>

<style scoped>
.alerts {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s3);
  border: 1px solid var(--assistant-edge, var(--aeg-color-border));
  border-radius: var(--aeg-radius-md);
  background: var(--assistant-card-base, var(--aeg-color-sunken));
}

.alerts__bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--aeg-space-s2);
}
.alerts__title {
  font-size: var(--aeg-font-md);
  font-weight: var(--aeg-weight-semibold);
  color: var(--aeg-color-text);
}
.alerts__count {
  padding: 0 var(--aeg-space-s2);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-tag-red-bg);
  color: var(--aeg-tag-red-text);
  font-size: var(--aeg-font-sm);
  font-variant-numeric: tabular-nums;
}
.alerts__count.is-drill {
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-overview-accent);
}
.alerts__filters {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.alerts__filters button {
  border: 1px solid transparent;
  background: transparent;
  padding: 5px 8px;
  border-radius: var(--aeg-radius-md);
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
  cursor: pointer;
}
.alerts__filters button[aria-pressed='true'] {
  border-color: var(--aeg-color-brand-line);
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-text);
}
.seat-settings summary {
  cursor: pointer;
  line-height: 32px;
  font-size: var(--aeg-font-sm);
  color: var(--aeg-color-overview-accent);
  overflow-wrap: anywhere;
}
.seat-settings summary span {
  float: right;
  font-size: var(--aeg-font-xs);
  color: var(--assistant-copy);
}
.seat-settings[open] summary { margin-bottom: 6px; }
.alerts__sync {
  font-size: var(--aeg-font-xs);
  color: var(--aeg-color-text-muted);
}
.alerts__sync--bad {
  color: var(--aeg-color-status-danger);
}
.alerts__refresh {
  margin-left: auto;
  border: 1px solid var(--aeg-color-border-strong);
  border-radius: var(--aeg-radius-sm);
  background: transparent;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
  min-height: 28px;
  padding: 2px 8px;
  cursor: pointer;
}
.alerts__refresh + .alerts__refresh { margin-left: 0; }

.alerts__seat {
  display: grid;
  gap: 6px;
  padding-bottom: 4px;
}
.alerts__key { min-width: 0; font-size: 13px; color: var(--assistant-copy, var(--aeg-color-text-secondary)); }
.alerts__seat-form,
.alerts__seat-status {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s2);
}
.alerts__seat-status {
  flex-wrap: wrap;
  font-size: var(--aeg-font-xs);
  color: var(--aeg-color-text-secondary);
}
.alerts__seat-current,
.alerts__seat-help {
  margin: 0;
}
.alerts__seat-current {
  color: var(--aeg-color-text);
  font-weight: var(--aeg-weight-semibold);
}
.alerts__seat-clear {
  margin-left: auto;
  padding: 2px 0;
  border: 0;
  color: inherit;
  background: transparent;
  text-decoration: underline;
  cursor: pointer;
}
.alerts__seat-label {
  font-size: var(--aeg-font-sm);
  color: var(--aeg-color-text-secondary);
  white-space: nowrap;
}
.alerts__seat-input {
  flex: 1;
  min-width: 0;
  border: 1px solid var(--assistant-field-edge, var(--aeg-color-border-strong));
  border-radius: var(--aeg-radius-sm);
  background: var(--assistant-field, var(--aeg-color-card));
  color: var(--aeg-color-text);
  font-size: 14px;
  min-height: 34px;
  padding: var(--aeg-space-s1) var(--aeg-space-s2);
}
.alerts__seat-input::placeholder { color: var(--assistant-copy, var(--aeg-color-text-secondary)); }

.alerts__notices {
  list-style: none;
  margin: 0 0 8px;
  padding: 0;
  display: grid;
  gap: 6px;
}

.alerts__notice {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-color-card);
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-xs);
  line-height: 1.5;
}

.alerts__notice-kind {
  flex: none;
  font-weight: 600;
}

.alerts__notice-text {
  flex: 1;
  min-width: 0;
  word-break: break-word;
}

.alerts__notice-close {
  flex: none;
  border: 0;
  background: transparent;
  cursor: pointer;
  font-size: 16px;
  line-height: 1;
  color: inherit;
  opacity: 0.65;
}

.alerts__message {
  margin: 0;
  font-size: var(--aeg-font-xs);
  color: var(--aeg-color-status-danger);
}

.alerts__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
}

.alert {
  display: flex;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s2);
  border: 1px solid var(--assistant-edge, var(--aeg-color-border));
  border-radius: var(--aeg-radius-md);
  background: var(--assistant-card-fill, var(--aeg-color-sunken));
  box-shadow: inset 0 1px 0 var(--aeg-color-glass-border);
}
.alert--drill {
  border-left: 3px solid var(--aeg-tag-orange-line);
}
.alert--selected {
  border-color: color-mix(in srgb, var(--aeg-color-overview-accent) 56%, var(--assistant-edge));
  box-shadow: inset 3px 0 var(--aeg-color-overview-accent);
}
.alert__level {
  flex: none;
  font-size: var(--aeg-font-xs);
  font-weight: var(--aeg-weight-semibold);
  white-space: nowrap;
  align-self: flex-start;
  padding: 2px var(--aeg-space-s1);
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-color-overview-panel);
}
.alert__body {
  flex: 1;
  min-width: 0;
}
.alert__headline {
  margin: 0;
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 3px var(--aeg-space-s2);
  font-size: var(--aeg-font-base);
  color: var(--aeg-color-text);
  overflow-wrap: anywhere;
}
.alert__tasks {
  border: 0;
  padding: 0;
  text-align: left;
  background: transparent;
  color: inherit;
  font: inherit;
  font-weight: var(--aeg-weight-semibold);
  cursor: pointer;
  overflow-wrap: anywhere;
}
.alert__tasks span, .alert__tasks:hover { color: var(--aeg-color-overview-accent); }
.alert__flag {
  flex: none;
  font-size: var(--aeg-font-xs);
  padding-inline: var(--aeg-space-s1);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-tag-orange-bg);
  color: var(--aeg-tag-orange-text);
}
.alert__flag--muted {
  background: var(--aeg-color-overview-panel);
  color: var(--aeg-color-text-secondary);
}
.alert__meta {
  margin: 2px 0 0;
  font-size: var(--aeg-font-sm);
  color: var(--assistant-copy, var(--aeg-color-text-secondary));
  font-variant-numeric: tabular-nums;
}
.alert__busy {
  margin: 2px 0 0;
  font-size: var(--aeg-font-xs);
  color: var(--aeg-color-text-muted);
}

.alert__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: var(--aeg-space-s2);
}
.alert__btn {
  min-height: 32px;
  border: 1px solid var(--assistant-edge, var(--aeg-color-border-strong));
  border-radius: var(--aeg-radius-sm);
  background: var(--assistant-card-base, transparent);
  color: var(--assistant-copy, var(--aeg-color-text-secondary));
  font-size: var(--aeg-font-sm);
  padding: 2px 8px;
  cursor: pointer;
}
.alert__btn--explain { color: var(--aeg-color-overview-accent); }
.alert__btn:hover:not(:disabled), .alerts__refresh:hover:not(:disabled) { border-color: var(--aeg-color-brand); }
@media (pointer: coarse) {
  .alert__btn, .alerts__refresh, .alerts__seat-input, .alerts__seat-clear { min-height: 42px; }
  .alert__btn { min-width: 44px; }
  .alerts__seat-input, .alert__transfer-input { font-size: 16px; }
}
/* 实底主色 + 反色字：浅底蓝字实测 4.37:1 过不了 11px 的 4.5 门槛（e2e 对比度判据），
   白压浅主色 5.98:1、深字压深主色 5.37:1，两主题都过 */
.alert__btn--primary {
  background: var(--aeg-color-brand);
  border-color: var(--aeg-color-brand);
  color: var(--aeg-color-text-inverse);
}
.alert__btn--primary:hover:not(:disabled) {
  background: var(--aeg-color-brand-hover);
  border-color: var(--aeg-color-brand-hover);
}
.alert__btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.alert__transfer {
  display: flex;
  gap: var(--aeg-space-s2);
  margin-top: var(--aeg-space-s2);
}
.alert__transfer-input {
  flex: 1;
  min-width: 0;
  border: 1px solid var(--assistant-field-edge, var(--aeg-color-border-strong));
  border-radius: var(--aeg-radius-sm);
  background: var(--assistant-field, var(--aeg-color-card));
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-xs);
  padding: 3px 8px;
}

.alerts__empty {
  margin: 0;
  font-size: var(--aeg-font-sm);
  color: var(--aeg-color-text-secondary);
}
.alerts__more { padding: 10px; text-align: center; }
.alerts__more button { color: inherit; border: 1px solid currentColor; border-radius: 10px; background: transparent; padding: 9px 16px; cursor: pointer; }
</style>
