<script setup lang="ts">
import { EnvironmentOutlined } from '@ant-design/icons-vue'
import { message, Alert as AAlert, Button as AButton, Input as AInput, InputNumber as AInputNumber, Tag as ATag, Textarea as ATextarea } from 'ant-design-vue'
import { computed, nextTick, reactive, ref, useId } from 'vue'

import type { OverviewCounty } from '@/api/overview'
import type { ReportDraftDto, ReportOutcomeDto } from '@/api/reports'
import { describeValidationError, isParserUnavailable, legSourceLabel, preflightReport, REPORT_LIMITS, reportsApi, toReportBody } from '@/api/reports'
import { HAZARD_LABELS, RISK_LABELS, type HazardType } from '@/api/types'
import { formatOperatingTime } from '@/utils/clock'

const props = withDefaults(
  defineProps<{
    initialRegionCode?: string
    initialReporter?: string
    initialHazardHint?: string
    /** 区划目录（可选）：有目录时给下拉选择，区划代码仍是唯一值来源。 */
    regionDirectory?: OverviewCounty[]
  }>(),
  { initialRegionCode: '', initialReporter: '', initialHazardHint: '', regionDirectory: () => [] },
)

const emit = defineEmits<{ (event: 'submitted', outcome: ReportOutcomeDto): void }>()

const form = reactive<ReportDraftDto>({
  reporter: props.initialReporter,
  region_code: props.initialRegionCode,
  hazard_hint: props.initialHazardHint,
  note: '',
  lat: null,
  lon: null,
})

const formId = useId()
const receipt = ref<HTMLElement>()
const fields = ref<HTMLFormElement>()
const receiptOpen = ref(false)
const submitting = ref(false)
const outcome = ref<ReportOutcomeDto | null>(null)
/** 保留后端字段校验详情，服务暂不可用时单独提示。 */
const backendError = ref('')
const unavailable = ref(false)

/** 只填了半边坐标：后端会整段当"没定位"处理，这里如实提醒而不是静默丢弃。 */
const halfCoordinate = computed(() => {
  const hasLat = typeof form.lat === 'number' && Number.isFinite(form.lat)
  const hasLon = typeof form.lon === 'number' && Number.isFinite(form.lon)
  return hasLat !== hasLon
})

/**
 * 刚受理的那条险情。真机测出来的问题是：提交成功后正文留在框里，回执看着
 * 像"还在跑"时就再点一次——同一条险情于是发出第二条预警（实测连点后
 * `POST /api/v1/reports` 从 1 变 2，两条链路两条预警）。
 *
 * 判重按「区划 + 正文」一起看：换个县报同一句话是另一条险情，合法；
 * 一字不改地再发一次才是重复。要再报就得改动正文或区划（新的泥位、新的雨量）。
 */
const filedKey = ref<string | null>(null)
function keyOf(body: { region_code: string; note: string }): string {
  return `${body.region_code}\u0000${body.note}`
}
const duplicateSubmit = computed(() => filedKey.value !== null && filedKey.value === keyOf(toReportBody(form)))

const levelColors = ['default', 'red', 'orange', 'gold', 'blue', 'default']

/** 常用灾种快选：点选写入枚举值（后端 `detect_hazard(hint=...)` 只认枚举值），再点一次取消。 */
const HAZARD_QUICK: Array<{ value: HazardType; label: string }> = [
  { value: 'debris_flow', label: HAZARD_LABELS.debris_flow },
  { value: 'landslide', label: HAZARD_LABELS.landslide },
  { value: 'rockfall', label: HAZARD_LABELS.rockfall },
  { value: 'avalanche', label: HAZARD_LABELS.avalanche },
  { value: 'lake_outburst', label: HAZARD_LABELS.lake_outburst },
]
const counties = computed(() => props.regionDirectory.filter(county => county && county.code && county.name))
const selectedCounty = computed(() => counties.value.find(county => county.code === form.region_code.trim().toUpperCase()) ?? null)
/** 选中快选后底层存的是后端认的枚举值，框里给一线人员看中文名。 */
const hazardDisplay = computed(() => {
  const value = form.hazard_hint ?? ''
  return HAZARD_LABELS[value as HazardType] ?? value
})

function toggleHazard(value: HazardType): void {
  if (submitting.value) return
  form.hazard_hint = form.hazard_hint === value ? '' : value
}

function pickCounty(event: Event): void {
  if (submitting.value) return
  form.region_code = (event.target as HTMLSelectElement).value
}

const locating = ref(false)
const geoStatus = ref('')
const geoFailed = ref(false)

/** 浏览器定位只作证据：填进经纬度框后用户仍可手动改，且后端不会拿坐标改判据。 */
function locate(): void {
  if (locating.value || submitting.value) return
  geoStatus.value = ''
  geoFailed.value = false
  const geolocation = globalThis.navigator?.geolocation
  if (!geolocation || typeof geolocation.getCurrentPosition !== 'function') {
    geoFailed.value = true
    geoStatus.value = '当前浏览器不支持定位，请手动填写经纬度。'
    return
  }
  locating.value = true
  geolocation.getCurrentPosition(
    (position) => {
      locating.value = false
      const lon = Number(position.coords.longitude.toFixed(6))
      const lat = Number(position.coords.latitude.toFixed(6))
      if (!Number.isFinite(lon) || !Number.isFinite(lat)) {
        geoFailed.value = true
        geoStatus.value = '定位结果无效，请手动填写经纬度。'
        return
      }
      form.lon = lon
      form.lat = lat
      geoFailed.value = false
      geoStatus.value = '已填入当前定位，请核对经纬度是否与现场一致。'
    },
    (error) => {
      locating.value = false
      geoFailed.value = true
      geoStatus.value = error.code === 1
        ? '定位权限被拒绝，请在浏览器中允许定位，或手动填写经纬度。'
        : '暂时无法获取定位（信号弱或超时），请手动填写经纬度。'
    },
    { enableHighAccuracy: true, timeout: 10_000, maximumAge: 60_000 },
  )
}
const chainRisk = computed(() => outcome.value?.chain.risk ?? null)
const levelMismatch = computed(() => {
  const initial = outcome.value?.parse.risk_level
  return initial != null && chainRisk.value != null && initial !== chainRisk.value.risk_level
})

function levelLabel(level: number | null): string {
  if (level === null) return '未定级'
  return `${RISK_LABELS[level as keyof typeof RISK_LABELS] ?? level}（${level} 级）`
}

// 只定位弹窗内部。页面上层可能还停在用户正在阅读的一条消息上。
function focusPanel(panel: HTMLElement): void {
  const body = panel.closest<HTMLElement>('.ant-modal-body')
  const wrap = panel.closest<HTMLElement>('.ant-modal-wrap')
  if (body) body.scrollTop = 0
  if (wrap) wrap.scrollTop = 0
  panel.focus({ preventScroll: true })
}

async function showReceipt(): Promise<void> {
  receiptOpen.value = true
  await nextTick()
  const panel = receipt.value
  if (!panel || !outcome.value) return
  // 用户可能在请求完成前关闭弹窗。仅在此时通知，避免叠在回执上。
  const wrap = panel.closest<HTMLElement>('.ant-modal-wrap')
  if (wrap && getComputedStyle(wrap).display === 'none') {
    if (!outcome.value.chain.ok) message.warning('已受理，处置未完成。请查看回执。')
    else message.success(outcome.value.human_review_required ? '上报已受理，需人工核签' : '上报已受理')
    return
  }
  focusPanel(panel)
}

async function editReport(): Promise<void> {
  receiptOpen.value = false
  await nextTick()
  if (fields.value) focusPanel(fields.value)
}

function deliverySummary(line: string): string {
  const count = line.match(/^执行智能体自报 (\d+) 条通道结果未采信（无 dispatcher 凭证）/)?.[1]
  if (count) return `智能体报告的 ${count} 条发送结果缺少凭证，送达情况以平台回执为准。`
  if (line === '预警文案取自执行智能体（送达记录仍由平台交付腿产生）') return '智能体提供预警文案，送达情况以平台回执为准。'
  return ''
}

const notices = computed(() => {
  const result = outcome.value
  if (!result) return []
  return [
    { title: '处置异常', id: 'chain-errors', lines: result.chain.errors },
    { title: '定级分歧', id: 'outcome-conflicts', lines: result.parse.conflicts },
    { title: '初判依据受限', id: 'outcome-degradations', lines: result.parse.degradations },
    { title: '处置降级', id: 'chain-degradations', lines: result.chain.degradations },
  ].filter(group => group.lines.length > 0).map(group => ({
    ...group,
    summary: deliverySummary(group.lines[0] ?? ''),
  }))
})

async function submit(): Promise<void> {
  if (submitting.value || duplicateSubmit.value) return
  const body = toReportBody(form)
  // 空正文、超长、区划代码写成小写——都在发出前按后端口径拦一次：
  // 省一个来回，更重要的是把原因说在这一格上，而不是等后端回一串英文。
  const blocked = preflightReport(body)
  if (blocked !== '') {
    // 上一条的回执必须先收掉：本地拦下意味着"这一次没发出去"，
    // 而屏幕上还挂着上一次成功的 `链路 trc_… ｜ 预警 wrn_…`，读的人以为那是刚提交这条的下落。
    outcome.value = null
    unavailable.value = false
    backendError.value = blocked
    return
  }
  submitting.value = true
  outcome.value = null
  backendError.value = ''
  unavailable.value = false
  try {
    const result = await reportsApi.submit(body)
    outcome.value = result
    filedKey.value = keyOf(body)
    await showReceipt()
    emit('submitted', result)
  } catch (error) {
    outcome.value = null
    if (isParserUnavailable(error)) {
      unavailable.value = true
      backendError.value = '请稍后重试，已填写的内容会保留在表单中。'
    } else {
      const detail = describeValidationError(error)
      // 非 422 直接用客户端构造好的那句（里面已有 HTTP 码与原因）：
      // 再冠一句"上报失败："就是两个前缀，读的人以为是两次故障。
      backendError.value = detail || (error instanceof Error ? error.message : '上报失败：原因未知')
    }
  } finally {
    submitting.value = false
  }
}

function reset(): void {
  outcome.value = null
  backendError.value = ''
  unavailable.value = false
}
</script>

<template>
  <div class="report-form">
    <form v-show="!receiptOpen" ref="fields" tabindex="-1" class="report-grid" data-testid="report-fields" :aria-busy="submitting" @submit.prevent>
      <div>
        <label :for="formId + '-reporter'">上报人 <span>必填</span></label>
        <a-input
          :id="formId + '-reporter'"
          v-model:value="form.reporter"
          :disabled="submitting"
          :maxlength="REPORT_LIMITS.reporter.max"
          aria-required="true"
          placeholder="姓名或值班名义"
          data-testid="field-reporter"
        />
      </div>
      <div>
        <label :for="formId + '-region'">区划代码 <span>必填</span></label>
        <select
          v-if="counties.length"
          class="county-select"
          :value="selectedCounty?.code ?? ''"
          :disabled="submitting"
          aria-label="从区划目录选择县区"
          data-testid="field-region-select"
          @change="pickCounty"
        >
          <option value="">手动填写区划代码</option>
          <option v-for="county in counties" :key="county.code" :value="county.code">
            {{ county.name }} · {{ county.prefecture }}（{{ county.code }}）
          </option>
        </select>
        <a-input
          :id="formId + '-region'"
          v-model:value="form.region_code"
          :disabled="submitting"
          :maxlength="24"
          aria-required="true"
          autocapitalize="characters"
          placeholder="例如 540121"
          data-testid="field-region"
        />
        <p v-if="selectedCounty" class="region-note" data-testid="field-region-selected">
          {{ selectedCounty.name }} · {{ selectedCounty.prefecture }}
          <template v-if="selectedCounty.code_conflict">（该代码在区划目录中有重名冲突，请人工核对）</template>
        </p>
      </div>
      <div class="wide">
        <label :for="formId + '-note'">
          险情描述 <span>必填</span>
          <span
            class="report-note__count"
            :class="{ 'report-note__count--full': form.note.length >= REPORT_LIMITS.note.max }"
            data-testid="note-count"
          >{{ form.note.length >= REPORT_LIMITS.note.max ? '已达上限 · ' : '' }}{{ form.note.length }} / {{ REPORT_LIMITS.note.max }} 字</span>
        </label>
        <a-textarea
          :id="formId + '-note'"
          v-model:value="form.note"
          :disabled="submitting"
          :rows="3"
          :maxlength="REPORT_LIMITS.note.max"
          aria-required="true"
          placeholder="请写明时间、地点和现场变化。例如，过去 24 小时降雨 95 毫米，沟道泥位抬升 1.2 米。"
          data-testid="field-note"
        />
      </div>
      <div class="wide extras">
        <div>
          <label :for="formId + '-hazard'">灾种 <span>选填</span></label>
          <a-input
            :id="formId + '-hazard'"
            :value="hazardDisplay || undefined"
            @update:value="form.hazard_hint = $event"
            :disabled="submitting"
            :maxlength="REPORT_LIMITS.hazard_hint.max"
            placeholder="例如 泥石流"
            data-testid="field-hazard-hint"
          />
          <div class="hazard-chips" role="group" aria-label="常用灾种快选">
            <button
              v-for="hazard in HAZARD_QUICK"
              :key="hazard.value"
              type="button"
              class="hazard-chip"
              :class="{ active: form.hazard_hint === hazard.value }"
              :aria-pressed="form.hazard_hint === hazard.value"
              :disabled="submitting"
              :data-testid="`hazard-chip-${hazard.value}`"
              @click="toggleHazard(hazard.value)"
            >{{ hazard.label }}</button>
          </div>
        </div>
        <div>
          <label :for="formId + '-lon'">经度 <span>选填</span></label>
          <a-input-number
            :id="formId + '-lon'"
            :value="form.lon ?? undefined"
            @update:value="form.lon = $event == null ? null : Number($event)"
            :disabled="submitting"
            :controls="false"
            :min="REPORT_LIMITS.lon.min"
            :max="REPORT_LIMITS.lon.max"
            :step="0.000001"
            placeholder="−180° 至 180°"
            data-testid="field-lon"
          />
        </div>
        <div>
          <label :for="formId + '-lat'">纬度 <span>选填</span></label>
          <a-input-number
            :id="formId + '-lat'"
            :value="form.lat ?? undefined"
            @update:value="form.lat = $event == null ? null : Number($event)"
            :disabled="submitting"
            :controls="false"
            :min="REPORT_LIMITS.lat.min"
            :max="REPORT_LIMITS.lat.max"
            :step="0.000001"
            placeholder="−90° 至 90°"
            data-testid="field-lat"
          />
        </div>
      </div>
      <div v-if="halfCoordinate" class="wide hint" role="status" data-testid="coordinate-warning">
        请同时填写经度和纬度。只填一项将按「未定位」处理。
      </div>
      <div class="wide geo">
        <button type="button" class="geo-btn" :disabled="submitting || locating" data-testid="field-geolocate" @click="locate">
          <EnvironmentOutlined aria-hidden="true" /> {{ locating ? '定位中…' : '使用当前定位' }}
        </button>
        <span class="geo-note">定位只作为上报证据，不改变定级。</span>
        <p v-if="geoStatus" class="geo-status" :class="{ failed: geoFailed }" role="status" data-testid="geo-status">{{ geoStatus }}</p>
      </div>
      <a-alert
        v-if="unavailable"
        class="wide"
        type="error"
        show-icon
        message="险情分析服务暂不可用，上报未提交"
        :description="backendError"
        data-testid="report-unavailable"
      />
      <div v-else-if="backendError" class="wide backend-error" role="alert" data-testid="report-error">{{ backendError }}</div>
      <div class="wide report-actions">
        <span v-if="duplicateSubmit" data-testid="duplicate-warning">
          已受理。为避免重复预警，请修改险情描述或区划后再报。
        </span>
        <span v-else>提交后进入处置流程，可能生成预警。</span>
        <a-button v-if="backendError" data-testid="report-reset" html-type="button" @click.prevent="reset">关闭提示</a-button>
        <a-button v-else-if="outcome && duplicateSubmit && !receiptOpen" data-testid="report-reopen" html-type="button" @click.prevent="showReceipt">
          查看回执
        </a-button>
        <a-button
          type="primary"
          html-type="button"
          :loading="submitting"
          :disabled="submitting || duplicateSubmit"
          data-testid="report-submit"
          @click.prevent="submit"
        >
          {{ submitting ? '提交中' : duplicateSubmit ? '已受理' : '提交上报' }}
        </a-button>
      </div>
    </form>

    <section
      v-if="outcome && receiptOpen"
      ref="receipt"
      tabindex="-1"
      class="outcome"
      :aria-labelledby="formId + '-result'"
      data-testid="report-outcome"
    >
      <div class="receipt-heading">
        <strong :id="formId + '-result'" :class="{ caution: !outcome.chain.ok }">
          {{ outcome.chain.ok ? '上报已受理' : '已受理，处置未完成' }}
        </strong>
        <button type="button" data-testid="report-reset" @click="editReport">返回表单</button>
      </div>
      <div class="conclusion">
        <div v-if="chainRisk" class="chain-verdict" data-testid="outcome-assessment">
          <div class="verdict">
            <span>处置链研判</span>
            <strong>{{ HAZARD_LABELS[chainRisk.hazard_type] ?? chainRisk.hazard_type }}</strong>
            <a-tag :color="levelColors[chainRisk.risk_level]">{{ levelLabel(chainRisk.risk_level) }}</a-tag>
          </div>
          <div class="facts">
            <span v-if="chainRisk.data_provenance?.is_mock" class="caution">模拟研判</span>
            <span>研判置信度 {{ (chainRisk.confidence * 100).toFixed(0) }}%</span>
          </div>
        </div>
        <div class="verdict" :class="{ initial: chainRisk }" data-testid="outcome-initial">
          <span>上报文本初判</span>
          <strong data-testid="outcome-hazard">{{ HAZARD_LABELS[outcome.parse.hazard_type] ?? outcome.parse.hazard_type }}</strong>
          <a-tag :color="levelColors[outcome.parse.risk_level ?? 0]" data-testid="outcome-level">
            {{ levelLabel(outcome.parse.risk_level) }}
          </a-tag>
        </div>
        <div class="facts">
          <span data-testid="outcome-decided-by">{{ legSourceLabel(outcome.parse.decided_by) }}</span>
          <span data-testid="outcome-confidence">初判置信度 {{ (outcome.parse.confidence * 100).toFixed(0) }}%</span>
        </div>
        <p v-if="levelMismatch" class="mismatch" data-testid="outcome-level-mismatch">
          初判与研判等级不同，{{ outcome.chain.warning_id ? '请查看预警记录核对发布等级。' : '请核对两项判定依据。' }}
        </p>
        <div class="review">
          <a-tag :color="outcome.human_review_required ? 'red' : 'green'" data-testid="outcome-review">
            {{ outcome.human_review_required ? '需人工核签' : '无需人工核签' }}
          </a-tag>
          <span>{{ outcome.chain.warning_id ? '已生成预警' : '未生成预警' }} · {{ outcome.chain.task_units.length }} 个任务</span>
        </div>
        <div v-if="outcome.review?.instance_id" class="ticket" data-testid="outcome-review-ticket">
          <strong>{{ outcome.review.pending_node ? '请在待核签工单中处理' : '核签工单' }}</strong>
          <span>{{ outcome.review.instance_id }}</span>
          <details>
            <summary>工单详情</summary>
            <p>待签节点 {{ outcome.review.pending_node ?? '—' }}</p>
            <p>可选操作 {{ outcome.review.options.join(' / ') || '—' }}</p>
            <p>核签接口 {{ outcome.review.decision_endpoint }}</p>
          </details>
        </div>
        <p v-else-if="outcome.human_review_required" class="ticket caution" data-testid="outcome-review-ticket">
          本次没有开出工单，请联系值班长核实。
        </p>
        <div v-if="outcome.report.report_id" class="ledger" data-testid="outcome-ledger">
          <RouterLink :to="{ path: '/field', query: { report: outcome.report.report_id } }" data-testid="outcome-ledger-link">
            查看现场信息 · {{ outcome.report.report_id }} →
          </RouterLink>
          <span v-if="outcome.report.created_at">入账 {{ formatOperatingTime(outcome.report.created_at) }}（UTC+8）</span>
        </div>
        <p v-else-if="outcome.report.ledger_error" class="ledger-error" data-testid="outcome-ledger-error">
          {{ outcome.report.ledger_error }}，本次上报未进入现场信息清单（不影响受理与处置）。
        </p>
      </div>

      <slot name="receipt-actions" :chain="outcome.chain" />

      <div v-if="notices.length" class="notices">
        <div v-for="group in notices" :key="group.id" :data-testid="group.id">
          <strong>{{ group.title }}</strong>
          <p>{{ group.summary || group.lines[0] }}</p>
          <details v-if="group.summary || group.lines.length > 1">
            <summary>{{ group.summary ? '查看原始记录' : '其余 ' + (group.lines.length - 1) + ' 条' }}</summary>
            <p v-for="(line, index) in (group.summary ? group.lines : group.lines.slice(1))" :key="index">{{ line }}</p>
          </details>
        </div>
      </div>

      <RouterLink
        v-if="outcome.chain.risk?.region_code && /^[0-9]{6}$/.test(outcome.chain.risk.region_code)"
        :to="{ name: 'workflow', query: { mode: 'research', from: 'report', region_code: outcome.chain.risk.region_code, hazard: outcome.chain.risk.hazard_type } }"
        data-testid="research-from-report"
      >带入多智能体研究 →</RouterLink>
      <dl class="chain" data-testid="outcome-chain">
        <dt>链路</dt><dd>{{ outcome.chain.trace_id }}</dd>
        <dt>预警</dt><dd>{{ outcome.chain.warning_id ?? '未生成' }}</dd>
        <dt>任务</dt><dd>{{ outcome.chain.task_units.length }} 个任务单元</dd>
        <dt>感知</dt><dd>{{ outcome.chain.stages.find(stage => stage.name === 'perceive')?.note || '—' }}</dd>
      </dl>
      <details v-if="chainRisk" class="evidence" data-testid="outcome-risk-evidence">
        <summary>处置链研判依据</summary>
        <p>{{ chainRisk.rationale }}</p>
        <p v-if="chainRisk.confidence_basis">{{ chainRisk.confidence_basis }}</p>
        <p v-if="chainRisk.data_provenance?.disclaimer">{{ chainRisk.data_provenance.disclaimer }}</p>
        <div class="facts">研判方 {{ chainRisk.assessed_by }}</div>
      </details>
      <details class="evidence" data-testid="outcome-legs">
        <summary>上报文本初判依据（{{ outcome.parse.legs.length }} 项）</summary>
        <div v-for="finding in outcome.parse.legs" :key="finding.leg" class="leg" :data-testid="`leg-${finding.leg}`">
          <div class="verdict">
            <a-tag :color="finding.used ? 'green' : 'default'">{{ finding.used ? '采纳' : '未采纳' }}</a-tag>
            <strong>{{ legSourceLabel(finding.leg) }}</strong>
          </div>
          <div class="facts">
            <span>{{ levelLabel(finding.risk_level) }}</span>
            <span>置信度 {{ (finding.confidence * 100).toFixed(0) }}%</span>
          </div>
          <p>{{ finding.rationale }}</p>
        </div>
      </details>
      <details class="evidence">
        <summary>上报原文与位置</summary>
        <div class="facts">
          <span>{{ outcome.report.reporter }} · {{ outcome.report.region_code }}</span>
          <span data-testid="outcome-intake">接入 {{ (outcome.intake_seconds * 1000).toFixed(0) }} ms</span>
        </div>
        <p>{{ outcome.report.location ? '经度 ' + outcome.report.location[0] + '° · 纬度 ' + outcome.report.location[1] + '°' : '未定位' }}</p>
        <p>{{ outcome.parse.text }}</p>
      </details>
    </section>
  </div>
</template>

<style scoped>
.report-form {
  container-type: inline-size;
  color: var(--aeg-color-text);
  font-size: 14px;
  line-height: 1.55;
}
.report-grid, .extras {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
.report-grid { padding-top: 10px; }
.wide { grid-column: 1 / -1; }
.extras { grid-template-columns: repeat(3, minmax(0, 1fr)); }
label {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 6px;
  font-weight: 600;
}
label span, .report-actions > span {
  color: var(--aeg-color-text-secondary);
  font-weight: 400;
  font-size: 13px;
}
.report-note__count { margin-left: auto; font-variant-numeric: tabular-nums; }
.report-form :deep(:is(.ant-input, .ant-input-number)) {
  width: 100%;
  min-height: 40px;
  color: var(--aeg-color-text);
  border-radius: 10px;
  background: var(--aeg-color-overview-tile);
  border-color: var(--aeg-color-border-strong);
}
.report-form :deep(:is(.ant-input, .ant-input-number):focus-within) {
  border-color: var(--aeg-color-masthead-tab);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--aeg-color-masthead-tab) 18%, transparent);
}
.report-form :deep(.ant-input-number-input) { height: 38px; }
.report-form :deep(textarea.ant-input) { padding-block: 10px; resize: vertical; }
.report-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  border-top: 1px solid var(--aeg-color-border-surface);
  padding-top: 16px;
}
.report-actions > span { flex: 1 1 200px; }
.report-actions :deep(.ant-btn) { height: 40px; padding-inline: 18px; border-radius: 10px; }
.hint, .backend-error, .conclusion, .notices {
  border-radius: 10px;
  padding: 12px 14px;
  overflow-wrap: anywhere;
}
.hint { background: var(--aeg-tag-orange-bg); }
.hint, .report-note__count--full, .notices strong, .caution { color: var(--aeg-tag-orange-text); }
.backend-error {
  color: var(--aeg-tag-red-text);
  background: var(--aeg-tag-red-bg);
  white-space: pre-wrap;
}
.outcome { overflow-wrap: anywhere; }
.report-grid:focus, .outcome:focus { outline: none; }
.outcome p { margin: 0; white-space: pre-wrap; }
.receipt-heading, .verdict, .review, .facts {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 10px;
}
.receipt-heading { justify-content: space-between; }
.receipt-heading strong { font-size: 16px; }
.receipt-heading button, .outcome summary {
  color: var(--aeg-color-masthead-tab);
  font: inherit;
  font-weight: 600;
  min-height: 44px;
  padding: 10px 0;
  cursor: pointer;
}
.receipt-heading button { background: none; border: 0; }
.receipt-heading button:hover, .outcome summary:hover { text-decoration: underline; }
.conclusion {
  background: var(--aeg-color-overview-tile);
  border: 1px solid var(--aeg-color-border-surface);
  margin-bottom: 12px;
}
.conclusion .verdict strong { font-size: 17px; }
.conclusion .verdict > span:first-child { font-size: 13px; }
.chain-verdict { border-bottom: 1px solid var(--aeg-color-border-surface); margin-bottom: 10px; padding-bottom: 6px; }
.conclusion .initial strong { font-size: 14px; }
.outcome .mismatch { margin-top: 8px; font-size: 13px; color: var(--aeg-tag-orange-text); }
.outcome :deep(.ant-tag) { margin-inline-end: 0; }
.facts, .review, .chain dt, .ticket span { color: var(--aeg-color-text-secondary); }
.facts { margin: 4px 0; font-size: 13px; }
.review, .ticket {
  border-top: 1px solid var(--aeg-color-border-surface);
  margin-top: 10px;
  padding-top: 10px;
}
.review { justify-content: space-between; font-size: 13px; }
.ticket strong { display: block; }
.outcome p.ticket { margin-top: 10px; }
.notices { background: var(--aeg-tag-orange-bg); margin-top: 10px; }
.notices > div + div { margin-top: 8px; }
.chain {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 6px 14px;
  margin: 14px 0;
  font-size: 13px;
}
.chain dd { margin: 0; }
.chain dd:nth-of-type(-n+2), .ticket span { font-family: ui-monospace, monospace; }
.evidence { border-top: 1px solid var(--aeg-color-border-surface); }
.evidence[open] { padding-bottom: 10px; }
.leg { padding-block: 8px; }
.leg + .leg { border-top: 1px solid var(--aeg-color-border-surface); }
.leg p { font-size: 13px; }
.county-select {
  width: 100%;
  min-height: 40px;
  margin-bottom: 8px;
  padding: 0 10px;
  color: var(--aeg-color-text);
  font: inherit;
  border-radius: 10px;
  border: 1px solid var(--aeg-color-border-strong);
  background: var(--aeg-color-overview-tile);
}
.county-select:focus-visible { outline: 2px solid var(--aeg-color-overview-accent); outline-offset: 1px; }
.region-note { margin: 6px 0 0; font-size: 13px; color: var(--aeg-color-text-secondary); }
.hazard-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.hazard-chip {
  min-height: 32px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--aeg-color-border-surface);
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text-secondary);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
  transition: background-color var(--aeg-motion-fast) ease, border-color var(--aeg-motion-fast) ease;
}
.hazard-chip:hover:not(:disabled) { color: var(--aeg-color-text); border-color: var(--aeg-color-border-strong); }
.hazard-chip.active { background: var(--aeg-tag-blue-bg); border-color: var(--aeg-tag-blue-line); color: var(--aeg-tag-blue-text); font-weight: 600; }
.hazard-chip:disabled { opacity: .6; cursor: not-allowed; }
.geo { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.geo-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 36px;
  padding: 4px 12px;
  border-radius: 10px;
  border: 1px solid var(--aeg-color-border-strong);
  background: var(--aeg-color-overview-tile);
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.geo-btn:hover:not(:disabled) { border-color: var(--aeg-color-overview-accent); color: var(--aeg-color-brand-hover); }
.geo-btn:disabled { opacity: .6; cursor: not-allowed; }
.geo-note { font-size: 13px; color: var(--aeg-color-text-secondary); }
.geo-status { flex: 1 0 100%; margin: 0; font-size: 13px; color: var(--aeg-tag-green-text); }
.geo-status.failed { color: var(--aeg-tag-orange-text); }
.ledger {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 10px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--aeg-color-border-surface);
  font-size: 13px;
}
.ledger a { display: inline-flex; align-items: center; min-height: 32px; color: var(--aeg-color-masthead-tab); font-weight: 600; }
.ledger span { color: var(--aeg-color-text-secondary); }
.ledger-error {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--aeg-tag-orange-bg);
  color: var(--aeg-tag-orange-text);
  font-size: 13px;
}
@container (max-width: 540px) {
  .report-grid, .extras { gap: 12px; }
  .extras { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .extras > :first-child, .report-actions > span { grid-column: 1 / -1; flex-basis: 100%; }
  .report-form :deep(:is(.ant-input, .ant-input-number-input)) { min-height: 44px; font-size: 16px; }
  .report-form :deep(.ant-input-number-input::placeholder) { font-size: 13px; }
  .report-actions :deep(.ant-btn) { height: 44px; flex: 1; }
  .county-select { min-height: 44px; font-size: 16px; }
  .hazard-chip { min-height: 40px; }
  .geo-btn { min-height: 44px; }
  .ledger a { min-height: 44px; }
}
@container (max-width: 420px) {
  .report-grid { grid-template-columns: minmax(0, 1fr); }
  label { flex-wrap: wrap; }
}
@container (max-width: 294px) {
  .report-grid, .extras { grid-template-columns: minmax(0, 1fr); }
}
</style>
