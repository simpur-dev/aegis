<script setup lang="ts">
/**
 * HandlingBar —— 助手面板里的「处置空间」条（设计文档 §6.1 / FR-4.1–4.4）。
 *
 * 这里只做呈现与处置，状态与对账都在 `useHandlingSpace`：
 * - 一条预警一个空间，空间里的任务按状态给按钮（待认领→认领，处置中→回执，随时可移交）；
 * - 版本冲突不当成"网络抖动"糊过去：后端 409 明确说"已被他人处置"，并重新对账；
 * - 席位输入与告警卡同源，不在本组件另存一份"我是谁"。
 */

import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'

import { operatorSeat } from '@/api/operatorSeat'
import type { HandlingTaskDto } from '@/api/spaces'
import { RISK_LABELS, type RiskLevel } from '@/api/types'
import { OVERVIEW_SOURCE_LABELS } from '@/api/overview'
import { alertSource, useAlerts } from '@/composables/useAlerts'
import { createHandlingSpace, useHandlingSpace } from '@/composables/useHandlingSpace'
import { useEventStream } from '@/composables/useEventStream'
import RecipientPicker from '@/components/duty/RecipientPicker.vue'
import { formatOperatingTime } from '@/utils/clock'

const emit = defineEmits<{ 'request-seat': [] }>()
const props = withDefaults(defineProps<{
  warningId?: string
  canTransfer?: boolean
  desk?: boolean
  readonly?: boolean
  checkSeat?: () => boolean
}>(), { canTransfer: true })
const pickerId = useId()
const { cards } = useAlerts()
const alerts = computed(() => new Map(cards.value.map(card => [card.warning_id, card])))

function spaceName(warningId: string, createdAt: string): string {
  const card = alerts.value.get(warningId)
  const time = formatOperatingTime(card?.created_at || createdAt)
  const title = card?.title?.replace(/（监测区域([0-9A-Z]+)）$/, ' · $1') || warningId
  return [card && OVERVIEW_SOURCE_LABELS[alertSource(card)], time.replace(/^\d{4}-/, ''), title].filter(Boolean).join(' · ')
}

const workspace = props.desk ? createHandlingSpace() : useHandlingSpace()
if (props.desk) {
  workspace.attachStream(useEventStream())
  onBeforeUnmount(workspace.reset)
}
const {
  spaces,
  currentSpaceId,
  detail,
  tasks,
  participants,
  syncing,
  detailLoading,
  missing,
  detailError,
  error,
  versionConflict,
  persistent,
  refresh,
  select,
  selectWarning,
  showRecent,
  claim,
  ack,
  transfer,
} = workspace
defineExpose({ refresh })

const visibleSpaces = computed(() => props.warningId
  ? spaces.value.filter((space) => space.warning_id === props.warningId)
  : spaces.value)
const selectedSpace = computed(() => visibleSpaces.value.find(space => space.space_id === currentSpaceId.value))
const warningContext = computed(() => {
  const selected = selectedSpace.value
  if (!selected) return null
  const alert = alerts.value.get(selected.warning_id)
  const warning = detail.value?.warning
  const timestamp = warning?.revoked_at || warning?.released_at || warning?.generated_at || selected.created_at
  return {
    title: warning?.title || alert?.title || selected.warning_id,
    regions: warning?.region_codes.join('、') || alert?.region_code || '',
    level: (warning?.risk_level ?? alert?.level) as RiskLevel | undefined,
    source: alert ? alertSource(alert) : 'unverified' as const,
    time: formatOperatingTime(timestamp),
    timeLabel: warning?.revoked_at ? '撤销' : warning?.released_at ? '发布' : warning?.generated_at ? '生成' : '建档',
    timestamp,
  }
})
const canAct = computed(() => !props.readonly && detail.value?.space.status === 'open' && !detailError.value &&
  (!props.warningId || detail.value?.space.warning_id === props.warningId))
const wrongWarning = computed(() => !!(props.warningId && detail.value && detail.value.space.warning_id !== props.warningId))
const taskFilter = ref<'all' | 'pending' | 'mine'>('all')
const mine = computed(() => tasks.value.filter(t => !!operatorSeat.value && t.assignee === operatorSeat.value))
const pending = computed(() => tasks.value.filter(t => t.status === 'pending'))
const reported = computed(() => tasks.value.filter(t => t.status === 'acked' || t.status === 'closed').length)
const visibleTasks = computed(() => taskFilter.value === 'mine' ? mine.value : taskFilter.value === 'pending' ? pending.value : tasks.value)
const showLoading = computed(() => detailLoading.value && !detail.value)

const busyId = ref('')
const receipt = ref('')
const message = ref('')
const transferringId = ref('')
const transferTarget = ref('')
watch([currentSpaceId, operatorSeat], () => {
  taskFilter.value = 'all'
  receipt.value = ''
  transferringId.value = transferTarget.value = message.value = ''
})

function ensureSeat(): boolean {
  if (!canAct.value) return false
  if (props.checkSeat) return props.checkSeat()
  if (operatorSeat.value) return true
  emit('request-seat')
  return false
}

const STATUS_LABELS: Record<string, string> = {
  pending: '待认领',
  claimed: '已认领',
  in_progress: '处置中',
  acked: '已回执',
  closed: '已关闭',
}

function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status
}

function onSelect(event: Event): void {
  const target = event.target as HTMLSelectElement
  message.value = ''
  select(target.value)
}

async function run(task: HandlingTaskDto, action: () => Promise<string>, success: string): Promise<void> {
  if (busyId.value !== '' || !ensureSeat()) return
  busyId.value = task.task_id
  receipt.value = ''
  const seat = operatorSeat.value
  try {
    const note = await action()
    if (seat === operatorSeat.value && currentSpaceId.value === task.space_id) {
      message.value = note
      if (props.desk && !note) receipt.value = success + ' · ' + (task.objective || task.stu_id)
    }
  } finally {
    busyId.value = ''
  }
}

const onClaim = (task: HandlingTaskDto) => run(task, () => claim(task), '已认领')
const onAck = (task: HandlingTaskDto) => run(task, () => ack(task), '回执已提交')

function toggleTransfer(task: HandlingTaskDto): void {
  if (!ensureSeat()) return
  transferringId.value = transferringId.value === task.task_id ? '' : task.task_id
  transferTarget.value = ''
  message.value = ''
}

async function confirmTransfer(task: HandlingTaskDto): Promise<void> {
  const target = transferTarget.value.trim()
  if (target === '') {
    message.value = '请填写受理席位编号。'
    return
  }
  await run(task, () => transfer(task, target), '已移交至 ' + target)
  if (!message.value) transferringId.value = ''
}

onMounted(() => {
  refresh()
})

watch(() => props.warningId, (warningId, previous) => {
  if (warningId) selectWarning(warningId)
  else if (previous) showRecent()
}, { immediate: true })
</script>

<template>
  <section class="handling" aria-label="处置空间" tabindex="-1" data-testid="handling-bar">
    <header class="handling__bar">
      <span class="handling__title">{{ desk ? '关联任务' : '处置空间' }}</span>
      <span v-if="syncing || detailLoading" class="handling__sync" data-testid="space-syncing" role="status">同步中…</span>
      <button v-if="!desk" class="handling__btn" type="button" data-testid="space-refresh" :disabled="syncing || detailLoading" @click="refresh()">刷新</button>
      <span v-else-if="detail && !wrongWarning && tasks.length" class="report-count" data-testid="duty-progress">已回执或关闭 {{ reported }} / {{ tasks.length }}</span>
      <slot name="size" />
    </header>

    <div v-if="visibleSpaces.length && !warningId" class="handling__picker">
      <label :for="pickerId">切换预警</label>
      <select
        :id="pickerId"
        class="handling__select"
        :value="currentSpaceId"
        data-testid="space-select"
        @change="onSelect"
      >
        <option v-if="!selectedSpace" :value="currentSpaceId" disabled>所选预警 · {{ currentSpaceId }}</option>
        <option v-for="space in visibleSpaces" :key="space.space_id" :value="space.space_id" :title="space.warning_id">
          {{ spaceName(space.warning_id, space.created_at) }} · {{ space.status === 'open' ? `未结 ${space.tasks_open}/${space.tasks_total}` : '已关闭' }}
        </option>
      </select>
    </div>

    <p v-if="error" class="handling__message" role="status" data-testid="space-error">{{ error }}</p>
    <p v-if="versionConflict" class="handling__message handling__message--warn" data-testid="space-conflict">
      {{ versionConflict }}
    </p>
    <p v-if="message && message !== versionConflict" class="handling__message" role="status" data-testid="space-message">{{ message }}</p>
    <p v-if="receipt" class="task-receipt" role="status" data-testid="task-receipt">
      {{ receipt }}
      <button type="button" aria-label="收起任务结果" @click="receipt = ''">×</button>
    </p>

    <p v-if="wrongWarning" class="handling__message" role="alert">任务与所选预警不匹配，已暂停办理，请刷新核对。</p>
    <p v-else-if="missing" class="handling__empty" role="status" data-testid="space-missing">
      这条预警没有对应的处置空间。
      <button v-if="!warningId" class="handling__seat" type="button" @click="showRecent()">回到最近处置</button>
    </p>
    <p v-else-if="showLoading" class="handling__empty" data-testid="space-loading">正在获取这条预警的任务…</p>
    <p v-else-if="!visibleSpaces.length && !syncing && !error" class="handling__empty" data-testid="space-empty">
      还没有处置空间。预警落地后会自动建立处置空间。
    </p>

    <template v-else-if="detail && selectedSpace">
      <div v-if="warningContext && (!desk || !alerts.has(selectedSpace.warning_id))" class="handling__context" data-testid="space-warning-context">
        <div class="handling__context-title">
          <span v-if="warningContext.level && RISK_LABELS[warningContext.level]" class="handling__level"
            :style="{ color: `var(--aeg-risk-text-${warningContext.level})` }">{{ RISK_LABELS[warningContext.level] }}</span>
          <strong>{{ warningContext.title }}</strong>
          <span class="handling__flag">{{ OVERVIEW_SOURCE_LABELS[warningContext.source] }}</span>
        </div>
        <div class="handling__context-meta">
          <span v-if="warningContext.regions">区划 {{ warningContext.regions }}</span>
          <time :datetime="warningContext.timestamp">{{ warningContext.timeLabel }} {{ warningContext.time }}</time>
        </div>
      </div>
      <div v-if="desk && tasks.length" class="task-filters" role="group" aria-label="筛选关联任务">
        <button type="button" :aria-pressed="taskFilter === 'all'" @click="taskFilter = 'all'">全部 {{ tasks.length }}</button>
        <button type="button" :aria-pressed="taskFilter === 'pending'" @click="taskFilter = 'pending'">待认领 {{ pending.length }}</button>
        <button type="button" :aria-pressed="taskFilter === 'mine'" @click="taskFilter = 'mine'">我负责 {{ mine.length }}</button>
      </div>
      <div v-if="!desk || detail.space.status !== 'open' || !persistent || !operatorSeat" class="handling__facts" data-testid="space-facts">
        <span>任务 {{ detail.tasks_total }}</span>
        <span v-if="detail.space.status !== 'open'">已关闭</span>
        <span>{{ participants.length ? '参与 ' + participants.join('、') : '尚无人认领' }}</span>
        <button v-if="canAct && !operatorSeat && tasks.length" type="button" class="handling__seat" data-testid="task-open-seat" @click="emit('request-seat')">
          设置值班席位
        </button>
        <span v-if="!persistent" class="handling__flag">仅保留至服务重启</span>
      </div>

      <p v-if="tasks.length === 0" class="handling__empty">这条预警下暂无任务。</p>
      <p v-else-if="!visibleTasks.length" role="status" class="handling__empty">
        {{ taskFilter === 'mine' ? (operatorSeat ? '当前席位还没有认领任务。' : '请先确认值班席位。') : '这条预警已无待认领任务。' }}
        <button class="handling__btn" type="button" @click="taskFilter = 'all'">查看全部</button>
      </p>
      <ul v-else class="handling__tasks" data-testid="space-tasks">
        <li v-for="task in visibleTasks" :key="task.task_id" class="handling__task" data-testid="space-task">
          <div class="handling__summary">
            <details v-if="task.objective">
              <summary>{{ task.objective }}</summary>
              <small>{{ task.stu_id }} · v{{ task.version }}<template v-if="task.sla_seconds"> · 时限 {{ task.sla_seconds % 60 ? task.sla_seconds + ' 秒' : task.sla_seconds / 60 + ' 分钟' }}</template></small>
            </details>
            <span v-else>{{ task.stu_id }}</span>
          </div>
          <div class="handling__task-foot">
            <span class="handling__meta">{{ statusLabel(task.status) }}<template v-if="task.assignee"> · {{ task.assignee }}</template></span>
            <span v-if="canAct" class="handling__actions">
              <button
                v-if="task.status === 'pending'"
                class="handling__btn"
                type="button"
                data-testid="task-claim"
                :disabled="busyId !== ''"
                @click="onClaim(task)"
              >
                认领
              </button>
              <button
                v-if="task.status === 'claimed' || task.status === 'in_progress'"
                class="handling__btn"
                type="button"
                data-testid="task-ack"
                :disabled="busyId !== ''"
                @click="onAck(task)"
              >
                回执
              </button>
              <button
                v-if="canTransfer && task.status !== 'closed'"
                class="handling__btn"
                type="button"
                data-testid="task-transfer"
                :disabled="busyId !== ''"
                @click="toggleTransfer(task)"
              >
                移交
              </button>
            </span>
          </div>
          <div v-if="canAct && canTransfer && transferringId === task.task_id" class="handling__transfer">
            <RecipientPicker v-if="desk" v-model="transferTarget" @confirm="confirmTransfer(task)" />
            <input v-else
              v-model="transferTarget"
              class="handling__input"
              data-testid="task-transfer-target"
              aria-label="受理席位编号"
              placeholder="受理席位编号"
              @keyup.enter="confirmTransfer(task)"
            />
            <button class="handling__btn" type="button" data-testid="task-transfer-confirm" :disabled="busyId !== '' || (desk && !transferTarget)" @click="confirmTransfer(task)">
              确认移交
            </button>
          </div>
          <span v-if="busyId === task.task_id" class="handling__busy">执行中…</span>
        </li>
      </ul>
    </template>
  </section>
</template>

<style scoped>
.report-count { margin-inline-start: auto; color: var(--aeg-color-text-secondary); font-size: 13px; white-space: nowrap; }
.task-receipt {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  margin: 0; padding: 5px 8px 5px 12px; border-radius: 10px;
  font-size: 14px; background: var(--aeg-color-brand-soft); color: var(--aeg-color-text); overflow-wrap: anywhere;
}
.task-receipt button { font-size: 18px; padding: 2px 10px; cursor: pointer; color: inherit; background: none; border: 0; }
.task-filters { display: flex; flex-wrap: wrap; gap: 6px; }
.task-filters button {
  font: inherit; font-size: 14px; color: var(--aeg-color-text-secondary); cursor: pointer; border-radius: 10px;
  padding: 5px 10px; background: transparent; border: 1px solid transparent; min-height: 34px;
}
.task-filters button[aria-pressed="true"], .task-filters button:hover {
  background: var(--aeg-color-brand-soft); color: var(--aeg-color-overview-accent); border-color: var(--aeg-color-border-strong);
}
.handling {
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s3);
  background: var(--aeg-color-card);
  border: 1px solid var(--assistant-edge, var(--aeg-color-border));
  border-radius: var(--aeg-radius-md);
  font-size: var(--aeg-font-sm);
  color: var(--aeg-color-text-secondary);
}
.handling__bar {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s3);
}
.handling__bar > button:first-of-type { margin-inline-start: auto; }
.handling__seat {
  margin-left: auto;
  padding: 0;
  border: 0;
  color: var(--aeg-color-brand-hover);
  background: transparent;
  font: inherit;
  text-align: start;
  text-decoration: underline;
  cursor: pointer;
}
.handling__title {
  font-size: var(--aeg-font-md);
  color: var(--aeg-color-text);
  font-weight: 600;
}
.handling__sync {
  color: var(--aeg-color-text-muted);
}
.handling__picker {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s2);
}
.handling__select,
.handling__input {
  border: 1px solid var(--assistant-field-edge, var(--aeg-color-border-strong));
  border-radius: var(--aeg-radius-md);
  background: var(--assistant-field, var(--aeg-color-alter));
  color: var(--aeg-color-text);
  padding: var(--aeg-space-s1) var(--aeg-space-s2);
  font-size: var(--aeg-font-sm);
}
.handling__select {
  flex: 1;
  min-width: 0;
  min-height: 34px;
  text-overflow: ellipsis;
}
.handling__input { flex: 1; min-width: 0; }
.handling__message {
  color: var(--aeg-color-status-danger);
}
.handling__message--warn {
  color: var(--aeg-color-status-warning);
}
.handling__empty {
  color: var(--aeg-color-text-secondary);
}
.handling__context {
  display: grid;
  gap: 5px;
  padding: 9px 11px;
  border: 1px solid var(--assistant-edge, var(--aeg-color-border));
  border-radius: var(--aeg-radius-md);
  background: var(--assistant-card-base, var(--aeg-color-overview-tile));
}
.handling__context-title, .handling__context-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 10px;
}
.handling__context-title { flex-wrap: nowrap; color: var(--aeg-color-text); overflow-wrap: anywhere; }
.handling__context-title strong { flex: 1; min-width: 0; }
.handling__context-title > span { flex: none; white-space: nowrap; }
.handling__context-meta { font-variant-numeric: tabular-nums; }
.handling__level { font-weight: 600; }
.handling__facts {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aeg-space-s3);
  align-items: center;
  overflow-wrap: anywhere;
}
.handling__flag {
  color: var(--aeg-color-status-warning);
}
.handling__tasks {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
  max-height: 180px;
  overflow-y: auto;
  list-style: none;
  margin: 0;
  padding: 0;
}
.handling__task {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s2);
  border: 1px solid var(--assistant-edge, var(--aeg-color-border));
  background: var(--assistant-card-fill, var(--aeg-color-sunken));
  box-shadow: inset 0 1px 0 var(--aeg-color-glass-border);
  border-radius: var(--aeg-radius-md);
}
.handling__summary {
  flex: 1;
  min-width: 125px;
  color: var(--aeg-color-text);
  font-size: 14px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.handling__summary summary { cursor: pointer; }
.handling__summary summary::marker { color: var(--assistant-copy, var(--aeg-color-text-secondary)); font-size: 10px; }
.handling__summary small, .handling__meta {
  display: block;
  font-size: 12px;
  color: var(--assistant-copy, var(--aeg-color-text-secondary));
}
.handling__actions {
  display: flex;
  gap: var(--aeg-space-s2);
}
.handling__task-foot { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; }
@container (max-width: 380px) {
  .handling__summary { flex-basis: 100%; }
  .handling__task-foot { width: 100%; justify-content: space-between; }
}
.handling__btn {
  border: 1px solid var(--assistant-edge, var(--aeg-color-border));
  border-radius: var(--aeg-radius-md);
  background: var(--assistant-card-base, var(--aeg-color-card));
  color: var(--aeg-color-text);
  padding: var(--aeg-space-s1) var(--aeg-space-s2);
  font-size: var(--aeg-font-sm);
  min-height: 30px;
  cursor: pointer;
}
.handling__btn:disabled {
  color: var(--aeg-color-text-muted);
  cursor: default;
}
.handling__btn:hover:not(:disabled) { border-color: var(--aeg-color-brand); }
@media (pointer: coarse) {
  .handling__btn, .handling__input, .handling__select { min-height: 40px; }
  .handling__input, .handling__select { font-size: 16px; }
}
.handling__transfer {
  display: flex;
  gap: var(--aeg-space-s2);
  width: 100%;
}
.handling__busy {
  color: var(--aeg-color-text-muted);
}
</style>
