/**
 * 报告文档的展示契约（阶段 21：总结论先行、图形化、全中文）。
 *
 * 钉住：
 *  · 总结论排第一，给中文等级与等级条；未定级不显示成低风险；
 *  · 建议 / 需要补充的数据 / 推演结果 紧随其后；
 *  · 过程类内容（逐条件、推理、证据、执行记录）默认折叠；
 *  · 界面上不出现英文标识（is_local=false、undetermined、字段名等）。
 */
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { ReportDocument as ReportDocumentDto } from '@/api/hazards'

import ReportDocument from './ReportDocument.vue'

function doc(): ReportDocumentDto {
  return {
    schema: 'aegis.report_document.v1',
    generated_at: '2026-12-23T00:00:00Z',
    sections: [
      {
        id: 'conclusion',
        title: '总结论',
        headline: '滑坡：危险性研判为中等（定性）',
        level_code: 'medium',
        level_cn: '中等',
        level_rank: 2,
        level_scale: ['低', '中等', '高'],
        level_note: '定性危险性研判，不是正式风险等级（正式等级需标定过的定量模型）。',
        outcome: { outcome: 'assessed', label: '已给出研判结论', reason: '决定性条件有数据支撑' },
        condition_signal: { level: 'medium', note: '条件信号不是正式等级' },
        formal_level: 'undetermined',
        formal_level_note: '正式等级需标定过的定量模型',
        key_gaps: [],
        top_requests: [],
        user_provided: { provided: true, is_simulated: true, fields: { rain_max_1h_mm: 21 } },
        banner: '本次研判使用了用户提供的模拟/构造数据，不代表真实观测。',
        note: '先看结论',
      },
      {
        id: 'advice',
        title: '防灾减灾建议',
        items: [
          { kind: '巡查', text: '加强巡查', kb_ref: 'KB-1', basis_label: '依据：某规范', hazard_factors: ['rainfall'], is_formal: false },
          { kind: '后续数据调查', text: '补充降雨观测', kb_ref: '', basis_label: '依据：数据缺口', hazard_factors: [], is_formal: false },
        ],
        notices: [],
        note: '全部为待人工审核的草稿',
      },
      {
        id: 'data_requests',
        title: '需要补充的数据',
        items: [
          { key: 'soil_moisture', item: '土壤含水率', why: '缺少观测', hint: '土壤含水率监测', priority: 'supporting' },
        ],
        note: '补齐这些数据后结论会更精确',
      },
      {
        id: 'projection',
        title: '推演结果',
        mode: '条件推演',
        items: [{ title: '若当前条件持续', trigger: '决定性条件已具备', outcome: '需按中等关注度布设巡查与监测', severity: 'medium' }],
        note: '推演不是预测：模型参数未标定、未独立验证。',
      },
      {
        id: 'study_area',
        title: '研究区与任务概况',
        task_overview: { research_goal: '分析波密县滑坡风险', task_status: 'completed', finished_at: '2026-12-23T00:10:00Z' },
        region_filter: { mode: 'spatial', matched: 1, text_matched: 22, text_matched_outside_area: 21 },
        location: { precision: 'exact', note: '精确=行政中心点表', source_name: 'DataV GeoAtlas 行政区划边界（阿里云）' },
        map: { available: true, center: { latitude: 29.86, longitude: 95.77 }, radius_km: 50, level: 'county', zones: [] },
        terrain: { available: true },
        environment: { available: true, unavailable: [] },
        danger_zones: { available: false },
      },
      {
        id: 'hazard_assessment',
        title: '风险研判',
        hazard_cn: '滑坡',
        formal_level: 'undetermined',
        formal_level_note: '证据不足时不给等级',
        result_kind: { kind: 'qualitative_evidence', label: '定性研判', note: '不是定量危险性' },
        assessment_outcome: { outcome: 'assessed', label: '已给出研判结论', reason: '决定性条件有数据支撑' },
        evidence_sufficiency_label: '证据一般',
        scope: 'hazard_only',
        conditions: [
          { key: 'rainfall_now', label: '当前降雨触发', role: 'decisive', status: 'supported', evidence: '最大 1 小时 21 mm', criterion_basis: 'Caine 1980' },
          { key: 'soil_moisture', label: '土壤含水率', role: 'supporting', status: 'unknown', evidence: '缺少观测', criterion_basis: '' },
        ],
        uncertainties: ['缺少土壤含水率'],
        missing_key_data: ['土壤含水率'],
      },
      {
        id: 'reasoning',
        title: '推理过程',
        steps: [{ rule: 'condition:rainfall_now', signal: 'supported', detail: '当前降雨触发：最大 1 小时 21 mm', role: 'decisive' }],
        note: '没有依据的推断不写进推理链',
      },
      {
        id: 'evidence',
        title: '证据与数据来源',
        local: { available: true, case_count: 1, cases: [{ event_id: 'E-1', time: '2015-01-01', region: '波密', is_local: true }], note: '空间口径' },
        cross_region: { available: true, cases: [{ case_id: 'A-1', country: '瑞士', is_local: false }], note: '仅供机理对照' },
        academic: { count: 2, entries: [] },
        unverified: { count: 4, entries: [] },
        literature: {
          available: true,
          records: [
            { title: 'Rainfall thresholds', year: 2021, doi: '10.1/x', source: 'crossref', publication_type: 'article', abstract_available: true, full_text_available: false, citable: true },
            { title: '会议摘要一篇', year: 2024, doi: '', source: 'openalex', publication_type: 'conference-abstract', abstract_available: false, full_text_available: false, citable: false },
          ],
        },
        criteria: [{ name: 'Caine (1980) 降雨强度—历时下限包络', citation: 'Caine 1980' }],
        data_sources: [{ name: '历史事件目录', available: true }],
        gaps: ['本项目没有文献检索能力'],
      },
      {
        id: 'agent_records',
        title: '智能体执行记录',
        records: [
          { agent: 'data_agent', cn_name: '数据智能体', status: 'completed', attempts: 1, summary: '命中 1 条' },
          { agent: 'risk_agent', cn_name: '风险智能体', status: 'failed', attempts: 2, summary: '研判失败' },
          { agent: 'simulation_agent', cn_name: '模拟推演智能体', status: 'waiting', attempts: 0, summary: '' },
        ],
        note: '同步执行下不会出现正在执行',
      },
      { id: 'export', title: '导出', formats: [{ id: 'markdown', label: 'Markdown', available: true }], note: '' },
    ],
    disclaimer: '本报告只重排上游交付物中的事实',
  }
}

describe('报告文档（结论先行、全中文）', () => {
  it('各段都渲染出来', () => {
    const wrapper = mount(ReportDocument, { props: { document: doc() } })

    for (const id of ['conclusion', 'advice', 'data-requests', 'projection', 'study-area', 'assessment', 'reasoning', 'evidence', 'agent-records', 'export']) {
      expect(wrapper.find(`[data-testid="doc-${id}"]`).exists(), id).toBe(true)
    }
  })

  it('总结论给中文等级与等级条，不出现英文', () => {
    const wrapper = mount(ReportDocument, { props: { document: doc() } })
    const conclusion = wrapper.find('[data-testid="doc-conclusion"]')

    expect(conclusion.text()).toContain('滑坡：危险性研判为中等（定性）')
    expect(conclusion.text()).toContain('中等')
    expect(conclusion.text()).toContain('不是正式风险等级')
    expect(conclusion.text()).not.toContain('undetermined')
    // 等级条：中等的格子点亮
    const active = conclusion.findAll('.report-doc__levelbar-item').filter((item) => item.attributes('data-active') === 'true')
    expect(active.length).toBe(2)
  })

  it('用户提供的模拟数据必须显式提示', () => {
    const wrapper = mount(ReportDocument, { props: { document: doc() } })

    expect(wrapper.find('[data-testid="doc-user-banner"]').text()).toContain('模拟')
  })

  it('建议与需要补充的数据在结论之后', () => {
    const wrapper = mount(ReportDocument, { props: { document: doc() } })
    const html = wrapper.html()

    expect(html.indexOf('doc-conclusion')).toBeLessThan(html.indexOf('doc-advice'))
    expect(html.indexOf('doc-advice')).toBeLessThan(html.indexOf('doc-data-requests'))
    expect(wrapper.find('[data-testid="doc-data-requests"]').text()).toContain('补充后可更精确')
  })

  it('推演结果标明不是预测', () => {
    const wrapper = mount(ReportDocument, { props: { document: doc() } })
    const projection = wrapper.find('[data-testid="doc-projection"]')

    expect(projection.text()).toContain('条件推演')
    expect(projection.text()).toContain('不是预测')
    expect(projection.text()).toContain('若当前条件持续')
  })

  it('跨区参考不出现英文标识，文献来源中文化', () => {
    const text = mount(ReportDocument, { props: { document: doc() } }).find('[data-testid="doc-evidence"]').text()

    expect(text).not.toContain('is_local')
    expect(text).toContain('跨区参考')
    expect(text).toContain('Crossref 文献库')
    expect(text).toContain('期刊论文')
    expect(text).toContain('不可作为正式引文')
  })

  it('过程类内容默认折叠', () => {
    const wrapper = mount(ReportDocument, { props: { document: doc() } })

    for (const id of ['doc-assessment', 'doc-reasoning', 'doc-evidence', 'doc-agent-records']) {
      const element = wrapper.find(`[data-testid="${id}"]`).element as HTMLDetailsElement
      expect(element.open, id).toBe(false)
    }
  })

  it('多灾种时共用段落不重复渲染', () => {
    const wrapper = mount(ReportDocument, { props: { document: doc(), hideShared: true } })

    expect(wrapper.find('[data-testid="doc-study-area"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="doc-agent-records"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="doc-export"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="doc-conclusion"]').exists()).toBe(true)
  })

  it('只渲染指定段落（外层单独展示共用内容）', () => {
    const wrapper = mount(ReportDocument, { props: { document: doc(), only: ['study_area', 'export'] } })

    expect(wrapper.find('[data-testid="doc-study-area"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="doc-export"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="doc-conclusion"]').exists()).toBe(false)
  })

  it('文档生成失败时如实显示错误', () => {
    const wrapper = mount(ReportDocument, {
      props: { document: { schema: 'aegis.report_document.v1', sections: [], error: '报告文档生成失败：X' } },
    })

    expect(wrapper.find('[data-testid="report-document-error"]').text()).toContain('报告文档生成失败')
  })
})
