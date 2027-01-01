import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { OverviewReading, OverviewRisk, OverviewSnapshot, OverviewWarning, RegionBrief } from '@/api/overview'
import RegionBriefComponent from '@/components/dashboard/RegionBrief.vue'
import { briefGaps, briefLive, briefNarrative, gapListText } from '@/components/dashboard/dutyAssessment'

const STAMP = '2026-11-30T02:35:00Z'
const RISK: OverviewRisk = {
  region_code: '540402', hazard_type: 'landslide', risk_level: 2, confidence: 0.8,
  is_mock: false, degraded: false, trace_id: 'trc_sample',
}

function brief(overrides: Partial<RegionBrief> = {}): RegionBrief {
  return {
    region_code: '540402', name: '巴宜区', prefecture: '林芝市', code_conflict: false, generated_at: STAMP,
    history: { status: 'ready', data: {
      total_events: 14, events: [{ hazard: 'rockfall', label: '崩塌', count: 12 }, { hazard: 'debris_flow', label: '泥石流', count: 2 }],
      dominant_hazard: '崩塌', peak_month: '7月', peak_year: '2021年', potential_sites: 3, glc_landslides: null,
      sources: ['sciencedb-road-census'], surveyed_at: '2026-11-21T10:46:44Z', window: '近 10 年（2013-01-01 起）',
      disclaimer: '公路沿线台账统计（非全县面覆盖）；先验供研判参考，不得据此抬等级',
      note: '年份和月份统计包含灾种未明确的已发生记录。', zero_classified: false,
    } },
    terrain: { status: 'ready', data: {
      latitude: 29.65, longitude: 94.36, radius_km: 8,
      elevation_m: { min: 2957, max: 4931, mean: 3590.4, median: 3590 },
      slope_deg: { mean_deg: 20.67, median_deg: 19.5, p90_deg: 38.98, max_deg: 62.1 },
      slope_bands: { lt15: 0.3973, b15_30: 0.2819, b30_45: 0.2871, ge45: 0.0337 },
      valid_cells: 310960, missing_cells: 0, slope_cells: 310000, tiles: ['N29E094'],
      source: 'Mapzen Terrain Tiles / Skadi · AWS Open Data · 1 arc-second',
      method: 'Horn 3×3 坡度（度）；1 角秒（约 30 m）格网；窗口内全部有效格点参与统计，空洞不插值。',
      window_note: '以县域行政中心点为圆心、半径 8 km；非全县范围。', computed_at: STAMP,
    } },
    literature: { status: 'ready', data: [
      { document: 'general', title: '西藏自治区地质灾害危险性评估报告编制及审查技术要求（试行）', publication: '导入的试行文本',
        locator: '转换版第 25 页', section: '第二章 4.1 地质灾害类型特征', topic: '崩塌调查要素',
        application: '核查危岩位置和堆积体记录。', scope: 'reference_only' },
      { document: 'general', title: '西藏自治区地质灾害危险性评估报告编制及审查技术要求（试行）', publication: '导入的试行文本',
        locator: '转换版第 14 页', section: '第二章 2.2 以往工作程度', topic: '资料溯源',
        application: '复核历史资料时，留意采集精度和成果时间。', scope: 'reference_only' },
    ] },
    precip: { status: 'ready', data: {
      station_id: 'PR-540121-01', source: 'CHM_PRE V2.1.1', dataset: 'precip-daily',
      years: ['2020', '2021', '2022'], months: 36, complete_months: 36, days: 1096,
    } },
    gaps: [], sources: [{ name: '区划目录', note: 'DataV 行政中心点' }, { name: '历史灾害画像', note: '公路沿线普查' }],
    ...overrides,
  }
}

function snapshotFor(code = '540402', options: {
  risk?: OverviewRisk | null
  warnings?: number
  readings?: { value: number | null; quality_flag: OverviewReading['quality_flag'] }[]
} = {}): OverviewSnapshot {
  const warnings: OverviewWarning[] = Array.from({ length: options.warnings ?? 1 }, (_, index) => ({
    warning_id: 'wrn_' + index, event_id: 'evt', trace_id: 'trc', title_zh: '现场预警', hazard_type: 'landslide', risk_level: 2,
    body_zh: '', released_at: STAMP, region_codes: [code], generated_at: STAMP, deliveries: [], audiences: [], channels: [],
    translation_pending: false, source_scope: 'field',
  }))
  const readings: OverviewReading[] = (options.readings ?? [{ value: 1.2, quality_flag: 'ok' }]).map((row, index) => ({
    station_id: 'STA' + index, region_code: code, metric: 'rain_10min', value: row.value, unit: 'mm',
    observed_at: STAMP, ingested_at: STAMP, source: 'test', quality_flag: row.quality_flag,
  }))
  const risk = options.risk === undefined ? RISK : options.risk
  return {
    scope: { region_code: code, metric: null, risk_window: 20 },
    generated_at: STAMP,
    alerts: { status: 'empty', as_of: STAMP, data: { urgent_count: 0, urgent_drill_count: 0 } },
    workflows: { status: 'empty', as_of: STAMP, data: { waiting_count: 0 } },
    risk: { status: 'empty', as_of: STAMP, data: { items: risk && risk.risk_level < 5 ? [risk] : [], selected: risk } },
    monitor: { status: readings.length ? 'ready' : 'empty', as_of: STAMP, data: { stations: [], readings, unlocated_count: 0, metrics: [] } },
    warnings: { status: warnings.length ? 'ready' : 'empty', as_of: STAMP, data: { items: warnings } },
  }
}

function mountBrief(props: Partial<{
  code: string; brief?: RegionBrief; snapshot?: OverviewSnapshot | null; pending: boolean; failed: boolean; paused: boolean
}> = {}) {
  return mount(RegionBriefComponent, {
    props: { code: '540402', brief: brief(), snapshot: snapshotFor(), pending: false, failed: false, paused: false, ...props },
  })
}

describe('区域风险简报', () => {
  it('按摘要、历史画像、驻地地形、方法参考与来源组织可核对的信息', () => {
    const wrapper = mountBrief()
    expect(wrapper.get('[data-testid="brief-live-risk"]').text()).toContain('滑坡 · 橙色')
    expect(wrapper.get('[data-testid="brief-live-warnings"]').text()).toContain('1 条现场预警')
    expect(wrapper.get('[data-testid="brief-live-monitor"]').text()).toContain('最新 1 个站点')
    const facts = wrapper.get('[data-testid="brief-facts"]').text()
    expect(facts).toContain('公路沿线台账近十年 14 起，以崩塌为主，7月记录最多')
    expect(facts).toContain('驻地周边 8 km 平均坡度 20.7°，≥30° 占 32%')
    expect(facts).toContain('历史降水档案覆盖 2020–2022 年（36/36 个完整月）')
    expect(wrapper.find('[data-testid="brief-gap-line"]').exists()).toBe(false)
    const history = wrapper.get('[data-testid="brief-history"]').text()
    expect(history).toContain('崩塌')
    expect(history).toContain('12 起')
    expect(history).toContain('泥石流')
    expect(history).toContain('7月')
    expect(history).toContain('2021年')
    expect(history).toContain('3 处')
    expect(history).toContain('年份和月份统计包含灾种未明确的已发生记录')
    expect(history).toContain('非全县面覆盖')
    const terrain = wrapper.get('[data-testid="brief-terrain"]').text()
    expect(terrain).toContain('2957–4931 m')
    expect(terrain).toContain('中位 3590 m')
    expect(terrain).toContain('20.7°')
    expect(terrain).toContain('90 分位 39.0°')
    expect(terrain).toContain('≥30° 32%')
    expect(terrain).toContain('取样依据')
    expect(terrain).toContain('1 张瓦片')
    expect(wrapper.get('.slope-band').attributes('aria-label')).toContain('<15° 占 40%')
    const literature = wrapper.get('[data-testid="brief-literature"]').text()
    expect(literature).toContain('崩塌调查要素')
    expect(literature).toContain('核查危岩位置和堆积体记录')
    expect(literature).toContain('转换版第 25 页')
    expect(literature).toContain('不代表本县实测结论')
    const gaps = wrapper.get('[data-testid="brief-gaps"]').text()
    expect(gaps).toContain('无已知缺口')
    expect(gaps).toContain('区划目录')
    expect(wrapper.text()).toContain('未收到现场告警不等于无风险')
    wrapper.unmount()
  })

  it('零起已识别事件不推断主导灾种和年月；未标出风险与站均缺测如实标注', () => {
    const zero = brief()
    zero.history = { status: 'ready', data: {
      ...zero.history.data!, total_events: 0, events: [], dominant_hazard: null, peak_month: null, peak_year: null, zero_classified: true,
      note: '已识别事件为 0 起，不能据此断定没有发生灾害或推断时间规律。',
    } }
    const wrapper = mountBrief({
      brief: zero,
      snapshot: snapshotFor('540402', { risk: { ...RISK, risk_level: 5 }, readings: [{ value: null, quality_flag: 'missing' }] }),
    })
    expect(wrapper.get('[data-testid="brief-facts"]').text()).toContain('历史台账已识别事件 0 起，不能据此断定没有发生灾害')
    const history = wrapper.get('[data-testid="brief-history"]').text()
    expect(history).toContain('已识别事件为 0 起')
    expect(history).not.toContain('高发')
    expect(wrapper.find('.hazard-bars').exists()).toBe(false)
    expect(wrapper.get('[data-testid="brief-live-risk"]').text()).toContain('近期研判未标出风险')
    expect(wrapper.get('[data-testid="brief-live-monitor"]').text()).toContain('所列站点均缺测')
    expect(wrapper.get('[data-testid="brief-gap-line"]').text()).toContain('所列站点均缺测')
    wrapper.unmount()
  })

  it('缺项显示原因和缺口清单，不把缺数据写成无风险', () => {
    const gaps = ['该县区暂无历史灾害画像（数据集未覆盖或尚未导入）', '驻地周边地形摘要未覆盖该县区。', '当前历史降水档案未覆盖该县区。']
    const empty = brief({
      history: { status: 'empty', reason: gaps[0], data: null },
      terrain: { status: 'empty', reason: gaps[1], data: null },
      precip: { status: 'empty', reason: gaps[2], data: null },
      literature: { status: 'empty', reason: '暂无适用方法参考。', data: null },
      gaps, sources: [{ name: '区划目录', note: 'DataV 行政中心点' }],
    })
    const wrapper = mountBrief({
      code: '540424', brief: empty,
      snapshot: snapshotFor('540424', { risk: null, warnings: 0, readings: [] }),
    })
    expect(wrapper.get('[data-testid="brief-facts"]').text())
      .toBe('暂无历史灾害画像；暂无驻地周边地形摘要；历史降水档案未覆盖该县区。')
    expect(wrapper.get('[data-testid="brief-live-risk"]').text()).toContain('近期暂无现场研判')
    expect(wrapper.get('[data-testid="brief-live-warnings"]').text()).toContain('未查到现场预警')
    expect(wrapper.get('[data-testid="brief-live-monitor"]').text()).toContain('暂无现场监测数据')
    const line = wrapper.get('[data-testid="brief-gap-line"]').text()
    expect(line).toContain('数据缺口 5 项')
    for (const gap of gaps) expect(line).toContain(gap)
    expect(line).toContain('近期暂无现场研判')
    expect(line).toContain('暂无现场监测数据')
    expect(wrapper.get('[data-testid="brief-history"]').text()).toContain(gaps[0])
    expect(wrapper.get('[data-testid="brief-terrain"]').text()).toContain(gaps[1])
    expect(wrapper.get('[data-testid="brief-literature"]').text()).toContain('暂无适用方法参考')
    wrapper.unmount()
  })

  it('读取中、失败重试与断网暂停各有明确状态', async () => {
    const pending = mountBrief({ brief: undefined, pending: true })
    expect(pending.get('[data-testid="region-brief"]').text()).toContain('正在读取')
    expect(pending.find('[data-testid="brief-facts"]').exists()).toBe(false)
    pending.unmount()

    const failed = mountBrief({ brief: undefined, failed: true })
    expect(failed.get('[data-testid="region-brief"]').text()).toContain('区域简报暂不可用')
    await failed.get('.brief__notice button').trigger('click')
    expect(failed.emitted('retry')).toHaveLength(1)
    failed.unmount()

    const retry = mountBrief({ failed: true })
    expect(retry.get('.brief__notice').text()).toContain('更新失败，显示上次读取结果')
    expect(retry.get('[data-testid="brief-history"]').text()).toContain('12 起')
    await retry.get('.brief__notice button').trigger('click')
    expect(retry.emitted('retry')).toHaveLength(1)
    retry.unmount()

    const paused = mountBrief({ paused: true })
    expect(paused.get('[data-testid="region-brief"]').text()).toContain('更新暂停')
    expect(paused.get('[data-testid="brief-live-risk"]').text()).toContain('更新暂停')
    expect(paused.get('[data-testid="brief-live-warnings"]').text()).toContain('更新暂停')
    expect(paused.get('[data-testid="brief-live-monitor"]').text()).toContain('更新暂停')
    expect(paused.get('[data-testid="brief-facts"]').text()).toContain('14 起')
    paused.unmount()
  })

  it('只使用与当前区划一致的实时快照，不串用其它区划的状态', () => {
    const other = snapshotFor('540402', { risk: { ...RISK, risk_level: 1 }, warnings: 3 })
    const live = briefLive(other, '540424', { pending: false, paused: false })
    expect(live.risk.text).toBe('等待数据')
    expect(live.warnings.text).toBe('等待数据')
    expect(live.monitor.text).toBe('等待数据')
    expect(live.gaps).toEqual([])
    const pending = briefLive(other, '540424', { pending: true, paused: false })
    expect(pending.risk.text).toBe('查询中')
    const paused = briefLive(other, '540402', { pending: false, paused: true })
    expect([paused.risk.text, paused.warnings.text, paused.monitor.text]).toEqual(['更新暂停', '更新暂停', '更新暂停'])
    expect(briefGaps(brief(), live)).toEqual([])
  })

  it('摘要句覆盖降水缺档与地形缺项，缺口清单去重', () => {
    const partial = brief({
      terrain: { status: 'empty', reason: '驻地周边地形摘要未覆盖该县区。', data: null },
      precip: { status: 'unavailable', reason: '历史降水档案暂不可用。', data: null },
      gaps: ['驻地周边地形摘要未覆盖该县区。', '历史降水档案暂不可用。'],
    })
    expect(briefNarrative(partial)).toBe('公路沿线台账近十年 14 起，以崩塌为主，7月记录最多；暂无驻地周边地形摘要；历史降水档案暂不可用。')
    const gaps = briefGaps(partial, { risk: { tone: 'none', text: '' }, warnings: { tone: 'none', text: '' }, monitor: { tone: 'none', text: '' }, gaps: ['历史降水档案暂不可用。', '暂无现场监测数据'] })
    expect(gaps).toEqual(['驻地周边地形摘要未覆盖该县区。', '历史降水档案暂不可用。', '暂无现场监测数据'])
    expect(briefNarrative(undefined)).toBe('')
    expect(gapListText(['当前历史降水档案未覆盖该县区。', '近期暂无现场研判', '暂无现场监测数据']))
      .toBe('当前历史降水档案未覆盖该县区。近期暂无现场研判；暂无现场监测数据')
  })
})
