<script setup lang="ts">
import { CloseOutlined, RightOutlined } from '@ant-design/icons-vue'

import { OVERVIEW_SOURCE_LABELS, type OverviewCounty, type OverviewReading, type OverviewRisk, type OverviewSelection, type OverviewWarning } from '@/api/overview'
import { HAZARD_LABELS, RISK_LABELS, type HazardType } from '@/api/types'
import { formatOperatingTime } from '@/utils/clock'
import { metricLabels as metrics } from '@/utils/telemetryLabels'

defineProps<{
  selection: NonNullable<OverviewSelection>
  title: string
  county?: OverviewCounty
  reading?: OverviewReading
  unlocated: boolean
  risk?: OverviewRisk | null
  warning?: OverviewWarning
  status?: 'outside_scope' | 'not_found' | 'selected' | null
  pending: boolean
  unavailable: boolean
}>()
defineEmits<{ clear: [] }>()
const titles = { station: '站点详情', region: '区划详情', warning: '预警详情' }
const qualityText = (quality: string) => ({ ok: '正常', missing: '缺测', drift: '读数漂移，待核验', suspect: '可疑读数，待核验' }[quality] ?? '待核验')
const hasValue = (reading: OverviewReading): boolean =>
  reading.value !== null && Number.isFinite(reading.value) && reading.quality_flag !== 'missing'
</script>

<template>
  <section class="object-detail" aria-label="选中对象" data-testid="overview-selection" tabindex="-1" @keydown.esc="$emit('clear')">
    <header>
      <h2 v-if="selection.kind === 'region'" id="overview-selection-title">{{ title }}<small v-if="county">{{ county.prefecture }} · {{ county.code }}</small></h2>
      <span v-else>{{ titles[selection.kind] }}</span>
      <button type="button" aria-label="清除选择" @click="$emit('clear')"><CloseOutlined aria-hidden="true" /></button>
    </header>
    <h2 v-if="selection.kind !== 'region'" id="overview-selection-title">{{ title }}</h2>
    <p v-if="selection.kind === 'region' && county?.code_conflict" class="object-detail__message">旧降水档案存在同号异地记录。请按行政区划与坐标核对，勿直接套用历史编号。</p>
    <p v-if="unavailable" class="object-detail__message" role="status">
      {{ reading || risk || warning ? '更新暂停，显示上次读取结果。' : '详情暂不可用。' }}
    </p>
    <p v-else-if="pending && !reading && !risk && !warning" class="object-detail__message" role="status">正在读取详情…</p>
    <p v-if="status === 'outside_scope'" class="object-detail__message">所选对象不属于链接中的区划。</p>
    <p v-else-if="status === 'not_found'" class="object-detail__message">
      {{ selection.kind === 'station' ? '当前站点未登记。' : '未查到这条预警。' }}
    </p>
    <template v-if="selection.kind === 'station' && status !== 'outside_scope' && status !== 'not_found'">
      <div v-if="reading" class="object-detail__reading">
        <span>{{ metrics[reading.metric] || reading.metric }}</span>
        <strong v-if="hasValue(reading)">{{ Number(reading.value!.toFixed(2)) }} <small>{{ reading.unit }}</small></strong>
        <strong v-else>缺测</strong>
      </div>
      <dl v-if="reading">
        <dt>观测时间</dt><dd>{{ formatOperatingTime(reading.observed_at) }}（北京时间）</dd>
        <dt>数据来源</dt><dd>{{ reading.source || '未登记' }}</dd>
        <dt>数据质量</dt><dd>{{ qualityText(reading.quality_flag) }}</dd>
      </dl>
      <p v-else-if="!pending && !unavailable" class="object-detail__message">暂无现场监测数据。</p>
    </template>
    <template v-if="selection.kind === 'region'">
      <dl v-if="risk">
        <dt>现场研判</dt><dd :style="risk.risk_level < 5 ? { color: 'var(--aeg-risk-text-' + risk.risk_level + ')' } : {}">{{ HAZARD_LABELS[risk.hazard_type] }} · {{ RISK_LABELS[risk.risk_level] }}<template v-if="risk.degraded"> · 降级研判</template></dd>
        <dt v-if="risk.assessed_at">研判时间</dt><dd v-if="risk.assessed_at">{{ formatOperatingTime(risk.assessed_at) }}（北京时间）</dd>
        <dt>研判依据</dt><dd>{{ risk.rationale || risk.disclaimer || '该记录未提供依据摘要' }}</dd>
      </dl>
      <p v-else-if="!pending && !unavailable" class="object-detail__message">近期暂无该区划的现场研判。</p>
      <RouterLink v-if="risk?.warning_id" class="object-detail__link"
        :to="{ path: '/dashboard', query: { region: selection.regionCode, warning: risk.warning_id } }">
        查看关联预警 <RightOutlined aria-hidden="true" />
      </RouterLink>
      <RouterLink v-if="risk?.trace_id" class="object-detail__link" :to="{ path: '/data-processing', query: { trace: risk.trace_id } }">
        查看数据依据 <RightOutlined aria-hidden="true" />
      </RouterLink>
    </template>
    <template v-if="selection.kind === 'warning' && warning">
      <dl>
        <dt>预警等级</dt><dd :style="warning.source_scope === 'field' ? { color: `var(--aeg-risk-text-${warning.risk_level})` } : {}">{{ RISK_LABELS[warning.risk_level] }} · {{ HAZARD_LABELS[warning.hazard_type as HazardType] || warning.hazard_type }}</dd>
        <dt>记录来源</dt><dd>{{ OVERVIEW_SOURCE_LABELS[warning.source_scope ?? 'unverified'] }}</dd>
        <dt>发布时间</dt><dd>{{ warning.released_at ? formatOperatingTime(warning.released_at) + '（北京时间）' : '未发布' }}</dd>
        <dt v-if="warning.revoked_at">撤销时间</dt><dd v-if="warning.revoked_at">{{ formatOperatingTime(warning.revoked_at) }}（北京时间）</dd>
      </dl>
      <p v-if="warning.source_scope !== 'field'" class="object-detail__message">仅显示记录，未在现场地图标注。</p>
      <nav aria-label="预警关联入口">
        <RouterLink class="object-detail__link" :to="{ path: '/warnings', hash: '#handling', query: { warning: warning.warning_id } }">
          查看处置 <RightOutlined aria-hidden="true" />
        </RouterLink>
        <RouterLink class="object-detail__link" :to="{ path: '/data-processing', query: { warning: warning.warning_id } }">
          查看数据依据 <RightOutlined aria-hidden="true" />
        </RouterLink>
      </nav>
    </template>
    <slot />
    <p v-if="unlocated && status !== 'not_found'" class="object-detail__message">
      {{ selection.kind === 'station' ? '未定位 · 此站坐标未登记。' : '未定位 · 仍可查看记录。' }}
    </p>
  </section>
</template>

<style scoped>
.object-detail {
  background-color: var(--overview-face); background-image: var(--overview-surface); border: 1px solid var(--overview-gleam);
  box-shadow: var(--overview-shadow);
  border-radius: var(--overview-radius); min-width: 0; padding: 12px 16px;
  overflow-wrap: anywhere; color: var(--aeg-color-text);
}
header h2 { color: var(--aeg-color-text); margin: 0; }
header { display: flex; justify-content: space-between; align-items: center; color: var(--aeg-color-text-secondary); font-size: 13px; }
button, .object-detail__link {
  display: inline-flex; gap: 6px; align-items: center; justify-content: center; min-height: 44px;
  padding: 0 9px; border: 1px solid var(--overview-border); border-radius: 8px; background: transparent;
  color: var(--overview-accent); font: inherit; font-size: 13px; cursor: pointer; text-decoration: none;
}
:is(button, .object-detail__link):hover { background: var(--overview-hover); }
:is(button, .object-detail__link):focus-visible { outline: 2px solid var(--aeg-color-overview-accent); outline-offset: 1px; }
h2 small { margin-inline-start: 10px; color: var(--overview-muted); font-size: 13px; font-weight: 400; }
h2 { font-size: 19px; line-height: 1.45; margin: 2px 0 9px; }
dl { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 12px 16px; padding-block: 14px 8px; border-top: 1px solid var(--overview-border); margin: 8px 0; font-size: 14px; }
dt, .object-detail__message { color: var(--overview-muted); }
dd { margin: 0; }
.object-detail__message { margin: 7px 0; font-size: 13px; }
.object-detail__reading { display: flex; align-items: baseline; flex-wrap: wrap; justify-content: space-between; gap: 4px 8px; padding: 8px 12px; background: linear-gradient(105deg, var(--overview-wash), var(--overview-subtle)); border-radius: 8px; }
.object-detail__reading strong { font-size: 22px; font-variant-numeric: tabular-nums; }
.object-detail__reading small { font-size: 13px; }
nav { display: flex; flex-wrap: wrap; gap: 6px; }
.object-detail__link { margin-top: 5px; }
</style>
