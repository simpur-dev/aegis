<script setup lang="ts">
/**
 * 人工上报入口（完善计划批次 B5）：群防群治/巡查上报的表单 + 提交回执。
 *
 * 为什么放在这里而不是"顺手在监测页写一段表单"：这条腿的价值在于**上报和监测事件走同一条链路**
 * （`container.py:544-550`），回执必须一次摊开——等级从哪一路来（`decided_by`）、
 * 每一路各自说了什么（`legs`）、哪里在降级（`degradations`）。只回一个"提交成功"
 * 就等于把平台已经说清楚的事实又咽回去了。
 *
 * 校验交给后端（`api/routers/drill.py` 的 `ReportIn`）：前端不另立一套判据，只把 422 的原文摊出来。
 * 唯一在这里做的判断是"只填了一个坐标"——后端会把整段坐标当没填（`api/routers/drill.py`），
 * 不提示就是骗用户"定位已发出"。
 */
import { message } from 'ant-design-vue'
import { computed, reactive, ref } from 'vue'

import type { LegFindingDto, ReportDraftDto, ReportOutcomeDto } from '@/api/reports'
import { describeValidationError, isParserUnavailable, legSourceLabel, preflightReport, REPORT_LIMITS, reportsApi, toReportBody } from '@/api/reports'
import { HAZARD_LABELS, RISK_LABELS } from '@/api/types'

const props = withDefaults(
  defineProps<{ initialRegionCode?: string; initialReporter?: string; initialHazardHint?: string }>(),
  { initialRegionCode: '', initialReporter: '', initialHazardHint: '' },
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

const submitting = ref(false)
const outcome = ref<ReportOutcomeDto | null>(null)
/** 后端原文：422 的校验 detail 或 503 的装配事实，一律不改写。 */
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

function levelLabel(level: number | null): string {
  if (level === null) return '未定级'
  return `${RISK_LABELS[level as keyof typeof RISK_LABELS] ?? level}（${level} 级）`
}

function legLevel(finding: LegFindingDto): string {
  return finding.risk_level === null ? '未给出等级' : levelLabel(finding.risk_level)
}

async function submit(): Promise<void> {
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
  backendError.value = ''
  unavailable.value = false
  try {
    const result = await reportsApi.submit(body)
    outcome.value = result
    filedKey.value = keyOf(body)
    message.success(`上报已进链路：${result.chain.trace_id}`)
    emit('submitted', result)
  } catch (error) {
    outcome.value = null
    if (isParserUnavailable(error)) {
      unavailable.value = true
      backendError.value = error instanceof Error ? error.message : String(error)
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
    <a-alert
      v-if="unavailable"
      type="error"
      show-icon
      banner
      message="解析腿未装配：上报入口当前不可用"
      :description="backendError"
      data-testid="report-unavailable"
    />

    <a-form layout="vertical" data-testid="report-fields">
      <a-row :gutter="12">
        <a-col :span="12">
          <a-form-item label="上报人（2..64 字，后端校验）">
            <a-input
              v-model:value="form.reporter"
              :maxlength="REPORT_LIMITS.reporter.max"
              placeholder="如：巡护员扎西"
              data-testid="field-reporter"
            />
          </a-form-item>
        </a-col>
        <a-col :span="12">
          <a-form-item label="区划代码（6..24 位大写字母/数字）">
            <a-input
              v-model:value="form.region_code"
              :maxlength="24"
              placeholder="如：540121"
              data-testid="field-region"
            />
          </a-form-item>
        </a-col>
      </a-row>
      <a-form-item label="灾种提示（可空，仅辅助规则词表）">
        <a-input
          v-model:value="form.hazard_hint"
          :maxlength="REPORT_LIMITS.hazard_hint.max"
          placeholder="如：泥石流"
          data-testid="field-hazard-hint"
        />
      </a-form-item>
      <a-form-item label="险情描述（4..2000 字，进三路融合解析）">
        <a-textarea
          v-model:value="form.note"
          :rows="3"
          :maxlength="REPORT_LIMITS.note.max"
          placeholder="如：24 小时累计降雨 95 毫米，沟道泥位抬升 1.2 米"
          data-testid="field-note"
        />
        <!-- 计数条自己渲染：正文是唯一可能写很长的格子，光有标题里那句"4..2000 字"看不见余量 -->
        <p
          class="report-note__count"
          :class="{ 'report-note__count--full': form.note.length >= REPORT_LIMITS.note.max }"
          data-testid="note-count"
        >
          {{ form.note.length }} / {{ REPORT_LIMITS.note.max }} 字{{ form.note.length >= REPORT_LIMITS.note.max ? '（再长就不收了）' : '' }}
        </p>
      </a-form-item>
      <a-row :gutter="12">
        <a-col :span="12">
          <a-form-item label="纬度（可选，只进证据链不改判据）">
            <a-input-number
              v-model:value="form.lat"
              style="width: 100%"
              :min="REPORT_LIMITS.lat.min"
              :max="REPORT_LIMITS.lat.max"
              :step="0.000001"
              data-testid="field-lat"
            />
          </a-form-item>
        </a-col>
        <a-col :span="12">
          <a-form-item label="经度（可选）">
            <a-input-number
              v-model:value="form.lon"
              style="width: 100%"
              :min="REPORT_LIMITS.lon.min"
              :max="REPORT_LIMITS.lon.max"
              :step="0.000001"
              data-testid="field-lon"
            />
          </a-form-item>
        </a-col>
      </a-row>
      <div v-if="halfCoordinate" class="hint" data-testid="coordinate-warning">
        只填了半边坐标：后端按「未定位」处理（`api/routers/drill.py`），这一条不会带上经纬度证据。
      </div>
      <div v-if="duplicateSubmit" class="hint" data-testid="duplicate-warning">
        这条区划 + 正文刚刚已经受理（回执在下面）。原样再发一次会产出第二条重复预警，
        所以按钮先按住：要报新的情况，改动正文或区划（新的泥位、新的雨量）就能提交。
      </div>
      <a-space>
        <a-button type="primary" :loading="submitting" :disabled="duplicateSubmit" data-testid="report-submit" @click="submit">
          提交上报
        </a-button>
        <a-button data-testid="report-reset" @click="reset">清空回执</a-button>
      </a-space>
    </a-form>

    <p v-if="backendError && !unavailable" class="backend-error" data-testid="report-error">{{ backendError }}</p>

    <div v-if="outcome" class="outcome" data-testid="report-outcome">
      <a-space wrap>
        <a-tag color="red" data-testid="outcome-level">{{ levelLabel(outcome.parse.risk_level) }}</a-tag>
        <a-tag data-testid="outcome-confidence">置信 {{ (outcome.parse.confidence * 100).toFixed(0) }}%</a-tag>
        <a-tag color="blue" data-testid="outcome-decided-by">
          定级来源：{{ legSourceLabel(outcome.parse.decided_by) }}
        </a-tag>
        <a-tag color="volcano" data-testid="outcome-hazard">{{ HAZARD_LABELS[outcome.parse.hazard_type] ?? outcome.parse.hazard_type }}</a-tag>
        <a-tag :color="outcome.human_review_required ? 'red' : 'green'" data-testid="outcome-review">
          {{ outcome.human_review_required ? '需人工核签' : '无需人工核签' }}
        </a-tag>
        <a-tag data-testid="outcome-intake">接入 {{ (outcome.intake_seconds * 1000).toFixed(0) }} ms</a-tag>
      </a-space>

      <RouterLink
        v-if="outcome.chain.risk?.region_code && /^[0-9]{6}$/.test(outcome.chain.risk.region_code)"
        :to="{ name: 'workflow', query: { mode: 'research', from: 'report', region_code: outcome.chain.risk.region_code, hazard: outcome.chain.risk.hazard_type } }"
        data-testid="research-from-report"
      >带入多智能体研究 →</RouterLink>
      <div class="chain" data-testid="outcome-chain">
        链路 {{ outcome.chain.trace_id }} ｜ 预警 {{ outcome.chain.warning_id ?? '未生成' }} ｜
        任务单元 {{ outcome.chain.task_units.length }} 个 ｜
        感知段 {{ outcome.chain.stages[0]?.note || '—' }}
      </div>

      <div v-if="outcome.review" class="chain" data-testid="outcome-review-ticket">
        核签工单 {{ outcome.review.instance_id ?? '未开出' }} ｜ 待签节点
        {{ outcome.review.pending_node ?? '—' }} ｜ 选项 {{ outcome.review.options.join(' / ') }} ｜
        签核入口 {{ outcome.review.decision_endpoint }}
      </div>
      <div v-else-if="outcome.human_review_required" class="chain" data-testid="outcome-review-ticket">
        需人工核签，但核签流程未注册：本次没有开出工单（后端返回 review=null）
      </div>

      <div class="legs" data-testid="outcome-legs">
        <div v-for="finding in outcome.parse.legs" :key="finding.leg" class="leg" :data-testid="`leg-${finding.leg}`">
          <a-tag :color="finding.used ? 'green' : 'default'">{{ finding.used ? '采纳' : '未采纳' }}</a-tag>
          <span class="leg-name">{{ legSourceLabel(finding.leg) }}</span>
          <span class="leg-fact">等级={{ legLevel(finding) }}</span>
          <span class="leg-fact">置信={{ (finding.confidence * 100).toFixed(0) }}%</span>
          <span class="leg-rationale">{{ finding.rationale }}</span>
        </div>
      </div>

      <ul v-if="outcome.parse.conflicts.length" class="verbatim" data-testid="outcome-conflicts">
        <li v-for="line in outcome.parse.conflicts" :key="line">{{ line }}</li>
      </ul>
      <ul v-if="outcome.parse.degradations.length" class="verbatim" data-testid="outcome-degradations">
        <li v-for="line in outcome.parse.degradations" :key="line">{{ line }}</li>
      </ul>
      <ul v-if="outcome.chain.errors.length" class="verbatim" data-testid="chain-errors">
        <li v-for="line in outcome.chain.errors" :key="line">{{ line }}</li>
      </ul>
      <ul v-if="outcome.chain.degradations?.length" class="verbatim" data-testid="chain-degradations">
        <li v-for="line in outcome.chain.degradations" :key="line">{{ line }}</li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.hint {
  color: #d46b08;
  font-size: 12px;
  margin-bottom: 8px;
}
.report-note__count {
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
  margin: 2px 0 0;
}
/* 撞到上限时后面再敲的字是被丢掉的，这一格要自己说得出"满了" */
.report-note__count--full {
  color: #d46b08;
}
.backend-error {
  color: #cf1322;
  font-size: 13px;
  margin-top: 8px;
  white-space: pre-wrap;
}
.outcome {
  margin-top: 12px;
  border-top: 1px solid rgba(0, 0, 0, 0.08);
  padding-top: 10px;
}
.chain {
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
  margin-top: 8px;
}
.legs {
  margin-top: 8px;
}
.leg {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: baseline;
  padding: 4px 0;
  border-bottom: 1px solid rgba(0, 0, 0, 0.06);
  font-size: 12px;
}
.leg-name {
  font-weight: 600;
}
.leg-fact {
  color: rgba(0, 0, 0, 0.55);
}
.leg-rationale {
  color: var(--aeg-color-text-secondary);
  flex: 1;
  min-width: 160px;
}
.verbatim {
  margin: 8px 0 0;
  padding-left: 20px;
  color: #d46b08;
  font-size: 12px;
}
</style>
