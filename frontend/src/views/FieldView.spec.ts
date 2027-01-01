/**
 * 现场信息页（/field）行为单测：清单、筛选、深链、席位与核签、补充、离线与错误态。
 *
 * 接口与工作流客户端全部替身；路由用真 memory history，跑的是真实的 `router.replace` 与 query 监听。
 */

import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type {
  FieldReportBoardDto,
  FieldReportDto,
  FieldReviewDto,
  FieldReportSupplementDto,
} from '@/api/fieldReports'
import { fieldReportsApi, FieldReportApiError } from '@/api/fieldReports'
import { lookupOperatorSeat, operatorSeat } from '@/api/operatorSeat'
import { fetchRegions, type OverviewCounty } from '@/api/overview'
import { WorkflowError, workflowApi } from '@/api/workflow'
import FieldView from '@/views/FieldView.vue'

vi.mock('@/api/fieldReports', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/fieldReports')>()
  return {
    ...actual,
    fieldReportsApi: { ...actual.fieldReportsApi, list: vi.fn(), detail: vi.fn(), addSupplement: vi.fn() },
  }
})
vi.mock('@/api/overview', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/overview')>()
  return { ...actual, fetchRegions: vi.fn() }
})
vi.mock('@/api/operatorSeat', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/operatorSeat')>()
  return { ...actual, lookupOperatorSeat: vi.fn() }
})
vi.mock('@/api/workflow', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/workflow')>()
  return { ...actual, workflowApi: { ...actual.workflowApi, submitDecision: vi.fn() } }
})

const mockedList = vi.mocked(fieldReportsApi.list)
const mockedDetail = vi.mocked(fieldReportsApi.detail)
const mockedAddSupplement = vi.mocked(fieldReportsApi.addSupplement)
const mockedRegions = vi.mocked(fetchRegions)
const mockedLookupSeat = vi.mocked(lookupOperatorSeat)
const mockedDecision = vi.mocked(workflowApi.submitDecision)

const STAMP = '2026-12-01T02:00:00.000Z'

const DUTY = { operator_id: 'duty01', display_name: '卓玛', role: 'duty' as const, active: true }

const STUBS = {
  AModal: {
    name: 'AModal',
    props: ['open', 'title', 'footer', 'width'],
    emits: ['update:open'],
    template: '<div class="field-modal"><slot v-if="open" /></div>',
  },
  'a-modal': {
    name: 'AModal',
    props: ['open', 'title', 'footer', 'width'],
    emits: ['update:open'],
    template: '<div class="field-modal"><slot v-if="open" /></div>',
  },
  ReportForm: {
    name: 'ReportForm',
    props: ['initialRegionCode', 'initialReporter', 'regionDirectory'],
    emits: ['submitted'],
    template: '<button type="button" data-testid="report-form-stub" @click="$emit(\'submitted\')">上报</button>',
  },
}

function review(overrides: Partial<FieldReviewDto> = {}): FieldReviewDto {
  return {
    required: false,
    state: 'not_required',
    instance_id: null,
    node_id: null,
    pending_node: null,
    instance_status: null,
    options: [],
    prompt: null,
    why: [],
    decision: null,
    reason: null,
    can_decide: false,
    ...overrides,
  }
}

function report(overrides: Partial<FieldReportDto> = {}): FieldReportDto {
  return {
    report_id: 'rpt_0123456789abcdef',
    reporter: '巡护员扎西',
    region_code: '540402',
    region_name: '巴宜区',
    prefecture: '林芝市',
    code_conflict: false,
    note: '24小时累计降雨95毫米，沟道泥位抬升1.2米，下游300人受威胁',
    hazard_hint: 'debris_flow',
    longitude: null,
    latitude: null,
    has_location: false,
    created_at: STAMP,
    trace_id: 'trc_0123456789abcdef',
    event_id: 'evt_0123456789ab',
    warning_id: 'wrn_0123456789abcdef',
    hazard_type: 'debris_flow',
    risk_level: 1,
    confidence: 0.93,
    decided_by: 'rule',
    needs_review: false,
    chain_hazard_type: 'debris_flow',
    chain_risk_level: 1,
    chain_ok: true,
    task_count: 2,
    status: 'filed',
    status_label: '已受理',
    review: review(),
    supplements: [],
    ...overrides,
  }
}

function pendingReport(overrides: Partial<FieldReportDto> = {}): FieldReportDto {
  return report({
    report_id: 'rpt_aaaaaaaaaaaaaaaa',
    reporter: '村民拉姆',
    note: '发生泥石流，请求红色预警',
    hazard_hint: null,
    trace_id: 'trc_aaaaaaaaaaaaaaaa',
    warning_id: null,
    risk_level: null,
    confidence: 0.42,
    decided_by: 'rule_declared',
    needs_review: true,
    chain_hazard_type: 'debris_flow',
    chain_risk_level: null,
    chain_ok: true,
    task_count: 0,
    status: 'needs_review',
    status_label: '待核实',
    review: review({
      required: true,
      state: 'pending',
      instance_id: 'wfi_review_1',
      node_id: 'review_1',
      pending_node: 'review_1',
      instance_status: 'awaiting_human',
      options: ['approve', 'adjust', 'reject'],
      prompt: '初判置信度不足，请值班员核实后签批。',
      why: ['上报文本未写明等级', '缺少阈值触发证据'],
      can_decide: true,
    }),
    ...overrides,
  })
}

function reviewedReport(overrides: Partial<FieldReportDto> = {}): FieldReportDto {
  return report({
    report_id: 'rpt_aaaaaaaaaaaaaaaa',
    reporter: '村民拉姆',
    note: '发生泥石流，请求红色预警',
    hazard_hint: null,
    trace_id: 'trc_aaaaaaaaaaaaaaaa',
    warning_id: null,
    risk_level: 1,
    confidence: 0.42,
    decided_by: 'rule_declared',
    needs_review: true,
    chain_hazard_type: 'debris_flow',
    chain_risk_level: 1,
    task_count: 1,
    status: 'reviewed',
    status_label: '已核实',
    review: review({
      required: true,
      state: 'approved',
      instance_id: 'wfi_review_1',
      node_id: 'review_1',
      pending_node: 'review_1',
      instance_status: 'completed',
      options: ['approve', 'adjust', 'reject'],
      prompt: '初判置信度不足，请值班员核实后签批。',
      why: ['上报文本未写明等级', '缺少阈值触发证据'],
      decision: { choice: 'approve', label: '通过', by: '卓玛', comment: '现场复核无误', level: null, operator_id: 'duty01' },
    }),
    ...overrides,
  })
}

function boardOf(items: FieldReportDto[], overrides: Partial<FieldReportBoardDto> = {}): FieldReportBoardDto {
  const counts = { filed: 0, needs_review: 0, reviewed: 0, review_unavailable: 0 }
  for (const item of items) counts[item.status] += 1
  return {
    items,
    count: items.length,
    total: items.length,
    window: 500,
    truncated: false,
    status_counts: counts,
    persistent: true,
    as_of: STAMP,
    ...overrides,
  }
}

function county(code: string, name: string): OverviewCounty {
  return { code, name, prefecture: '林芝市', latitude: 29.65, longitude: 94.36, code_conflict: false, archive: null }
}

function directory() {
  return {
    as_of: STAMP,
    source: 'test',
    archive_available: true,
    counties: [county('540402', '巴宜区'), county('540424', '波密县')],
  }
}

const wrappers: VueWrapper[] = []

async function render(path = '/field') {
  const Empty = { template: '<span />' }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/field', name: 'field', component: FieldView },
      ...['/dashboard', '/assistant', '/warnings'].map((routePath) => ({ path: routePath, component: Empty })),
    ],
  })
  await router.push(path)
  await router.isReady()
  const wrapper = mount(RouterView, { global: { plugins: [router], stubs: STUBS } })
  wrappers.push(wrapper)
  await flushPromises()
  return { wrapper, router }
}

function stubMatchMedia(matches: boolean) {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }))
}

beforeEach(() => {
  operatorSeat.value = ''
  localStorage.clear()
  mockedList.mockReset().mockResolvedValue(boardOf([]))
  mockedDetail.mockReset()
  mockedAddSupplement.mockReset()
  mockedRegions.mockReset().mockResolvedValue(directory())
  mockedLookupSeat.mockReset().mockImplementation(async (value: string) =>
    value === 'duty01' ? DUTY : { operator_id: null, display_name: null, role: null, active: null },
  )
  mockedDecision.mockReset().mockResolvedValue(undefined as never)
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
  vi.unstubAllGlobals()
})

afterEach(() => {
  vi.useRealTimers()
  for (const wrapper of wrappers.splice(0)) {
    try {
      wrapper.unmount()
    } catch {
      // 已经在用例里手动卸载过
    }
  }
})

describe('清单、汇总与详情', () => {
  it('清单按后端返回渲染，点行直接在本地切换详情，不重复打详情接口', async () => {
    const filed = report()
    const pending = pendingReport()
    const reviewed = reviewedReport({ report_id: 'rpt_bbbbbbbbbbbbbbbb' })
    mockedList.mockResolvedValue(boardOf([pending, reviewed, filed]))
    const { wrapper } = await render()

    expect(mockedList).toHaveBeenCalledWith({ limit: 100, region_code: undefined }, expect.anything())
    const rows = wrapper.findAll('[data-testid="field-row"]')
    expect(rows).toHaveLength(3)
    expect(rows.map((row) => row.find('[data-testid="row-status"]').text())).toEqual(['待核实', '已核实', '已受理'])
    expect(wrapper.get('[data-testid="field-view"]').text()).toContain('1 条待人工核实')
    expect(wrapper.get('[data-testid="field-freshness"]').text()).toContain('每 15 秒自刷')
    expect(wrapper.find('[data-testid="field-persistent-note"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="field-detail-empty"]').exists()).toBe(true)

    await rows[2]!.trigger('click')
    await flushPromises()
    expect(mockedDetail).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="detail-note"]').text()).toContain('24小时累计降雨95毫米')
    expect(wrapper.get('[data-testid="detail-report-id"]').text()).toBe('rpt_0123456789abcdef')
    expect(wrapper.get('[data-testid="detail-disposition"]').text()).toContain('泥石流')
    expect(wrapper.get('[data-testid="detail-disposition"]').text()).toContain('红色（1 级）')
    expect(wrapper.get('[data-testid="detail-warning-link"]').attributes('href')).toContain('/warnings?warning=wrn_0123456789abcdef')
    expect(wrapper.get('[data-testid="review-not-required"]').text()).toContain('无需人工核签')
  })

  it('状态汇总条、搜索与清除筛选都在本地收窄清单', async () => {
    mockedList.mockResolvedValue(boardOf([pendingReport(), reviewedReport({ report_id: 'rpt_bbbbbbbbbbbbbbbb' }), report()]))
    const { wrapper } = await render()

    await wrapper.get('[data-testid="status-tile-needs_review"]').trigger('click')
    expect(wrapper.findAll('[data-testid="field-row"]')).toHaveLength(1)
    expect(wrapper.get('[data-testid="status-tile-needs_review"]').attributes('aria-pressed')).toBe('true')
    expect(wrapper.get('[data-testid="field-filter-summary"]').text()).toContain('筛选后 1 条')

    await wrapper.get('[data-testid="status-tile-needs_review"]').trigger('click')
    expect(wrapper.findAll('[data-testid="field-row"]')).toHaveLength(3)
    expect(wrapper.get('[data-testid="status-tile-needs_review"]').attributes('aria-pressed')).toBe('false')

    await wrapper.get('[data-testid="field-search"]').setValue('扎西')
    expect(wrapper.findAll('[data-testid="field-row"]')).toHaveLength(1)
    await wrapper.get('[data-testid="field-clear-filters"]').trigger('click')
    expect(wrapper.findAll('[data-testid="field-row"]')).toHaveLength(3)
    expect(wrapper.find('[data-testid="field-filter-summary"]').exists()).toBe(false)

    await wrapper.get('[data-testid="field-search"]').setValue('不存在的关键词')
    expect(wrapper.get('[data-testid="field-empty"]').text()).toContain('没有符合筛选条件')
  })

  it('区划筛选查询后端并同步到地址栏，深链带 region 时首屏就按区划查', async () => {
    mockedList.mockResolvedValue(boardOf([report()]))
    const { wrapper, router } = await render('/field?region=540402')
    expect(mockedList).toHaveBeenLastCalledWith({ limit: 100, region_code: '540402' }, expect.anything())
    expect(wrapper.get('[data-testid="field-region-filter"]').element).toHaveProperty('value', '540402')

    mockedList.mockClear()
    await wrapper.get('[data-testid="field-region-filter"]').setValue('540424')
    await flushPromises()
    expect(mockedList).toHaveBeenLastCalledWith({ limit: 100, region_code: '540424' }, expect.anything())
    expect(router.currentRoute.value.query.region).toBe('540424')
    const options = wrapper.findAll('[data-testid="field-region-filter"] option').map((option) => option.text())
    expect(options).toContain('巴宜区（540402）')
    expect(options).toContain('波密县（540424）')
  })

  it('深链指向清单里没有的记录时补拉详情；404 如实说未找到，关闭即清掉地址栏参数', async () => {
    mockedDetail.mockRejectedValueOnce(new FieldReportApiError(404, '现场信息不存在。'))
    const { wrapper, router } = await render('/field?report=rpt_cccccccccccccccc')
    expect(mockedDetail).toHaveBeenCalledWith('rpt_cccccccccccccccc', expect.anything())
    const error = wrapper.get('[data-testid="field-detail-error"]')
    expect(error.text()).toContain('未找到这条现场信息')

    await wrapper.get('[data-testid="detail-clear"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.report).toBeUndefined()
    expect(wrapper.find('[data-testid="field-detail-error"]').exists()).toBe(false)
  })

  it('深链指向清单里的记录时直接展示，不再打详情接口', async () => {
    const pending = pendingReport()
    mockedList.mockResolvedValue(boardOf([pending]))
    const { wrapper } = await render('/field?report=rpt_aaaaaaaaaaaaaaaa')
    expect(mockedDetail).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="detail-note"]').text()).toBe('发生泥石流，请求红色预警')
    expect(wrapper.get('[data-testid="row-status"]').element.closest('button')?.classList.contains('active')).toBe(true)
  })
})

describe('人工核实（席位 + 工作流签批）', () => {
  it('未确认席位就点通过会提示先确认；确认席位后提交通过并刷新为已核实', async () => {
    mockedList
      .mockResolvedValueOnce(boardOf([pendingReport()]))
      .mockResolvedValue(boardOf([reviewedReport()]))
    mockedDetail.mockResolvedValue(reviewedReport())
    const { wrapper } = await render()
    await wrapper.get('[data-testid="field-row"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="review-prompt"]').text()).toContain('请值班员核实后签批')
    expect(wrapper.get('[data-testid="review-why"]').text()).toContain('缺少阈值触发证据')
    expect(wrapper.find('[data-testid="seat-input"]').exists()).toBe(true)

    await wrapper.get('[data-testid="review-approve"]').trigger('click')
    expect(wrapper.get('[data-testid="review-error"]').text()).toBe('请先确认值班席位（值班员及以上）后再签批。')
    expect(mockedDecision).not.toHaveBeenCalled()

    await wrapper.get('[data-testid="seat-input"]').setValue('duty01')
    await wrapper.get('[data-testid="seat-confirm"]').trigger('submit')
    await flushPromises()
    expect(mockedLookupSeat).toHaveBeenCalledWith('duty01')
    expect(operatorSeat.value).toBe('duty01')
    expect(wrapper.get('[data-testid="seat-current"]').text()).toContain('卓玛（值班员）')

    await wrapper.get('[data-testid="review-comment"]').setValue('现场复核无误')
    await wrapper.get('[data-testid="review-approve"]').trigger('click')
    await flushPromises()
    expect(mockedDecision).toHaveBeenCalledWith('wfi_review_1', 'review_1', {
      choice: 'approve',
      by: '卓玛',
      comment: '现场复核无误',
    })
    expect(wrapper.get('[data-testid="review-notice"]').text()).toBe('核签已提交：通过。')
    expect(wrapper.get('[data-testid="review-done"]').text()).toContain('通过')
    expect(wrapper.get('[data-testid="review-done"]').text()).toContain('卓玛')
    expect(wrapper.get('[data-testid="review-done"]').text()).toContain('duty01')
    expect(wrapper.get('[data-testid="detail-status"]').text()).toBe('已核实')
  })

  it('更正必须选定等级，提交时带 level；驳回不需要等级', async () => {
    operatorSeat.value = 'duty01'
    mockedList.mockResolvedValue(boardOf([pendingReport()]))
    mockedDetail.mockResolvedValue(pendingReport())
    const { wrapper } = await render()
    await wrapper.get('[data-testid="field-row"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="seat-current"]').text()).toContain('卓玛')

    await wrapper.get('[data-testid="review-adjust"]').trigger('click')
    expect(wrapper.get('[data-testid="review-error"]').text()).toBe('选择「更正」时请先选定更正后的风险等级。')
    expect(mockedDecision).not.toHaveBeenCalled()

    await wrapper.get('[data-testid="review-level"]').setValue('2')
    await wrapper.get('[data-testid="review-adjust"]').trigger('click')
    await flushPromises()
    expect(mockedDecision).toHaveBeenLastCalledWith('wfi_review_1', 'review_1', {
      choice: 'adjust',
      by: '卓玛',
      comment: '',
      level: 2,
    })

    await wrapper.get('[data-testid="review-reject"]').trigger('click')
    await flushPromises()
    expect(mockedDecision).toHaveBeenLastCalledWith('wfi_review_1', 'review_1', {
      choice: 'reject',
      by: '卓玛',
      comment: '',
    })
  })

  it('签批接口 401 / 403 / 400 各有说法：400 还会重读清单对齐状态', async () => {
    operatorSeat.value = 'duty01'
    mockedList.mockResolvedValue(boardOf([pendingReport()]))
    mockedDetail.mockResolvedValue(pendingReport())
    const { wrapper } = await render()
    await wrapper.get('[data-testid="field-row"]').trigger('click')
    await flushPromises()

    mockedDecision.mockRejectedValueOnce(new WorkflowError('internal', 401, '未携带值班席位'))
    await wrapper.get('[data-testid="review-approve"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="review-error"]').text()).toBe('核签需要先确认值班席位（值班员及以上）。')

    mockedDecision.mockRejectedValueOnce(new WorkflowError('internal', 403, '当前席位无权签批'))
    await wrapper.get('[data-testid="review-approve"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="review-error"]').text()).toBe('当前席位无权签批')

    const before = mockedList.mock.calls.length
    mockedDecision.mockRejectedValueOnce(new WorkflowError('validation_failed', 400, '该节点已不处于待办状态'))
    await wrapper.get('[data-testid="review-approve"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="review-error"]').text()).toBe('该节点已不处于待办状态')
    expect(mockedList.mock.calls.length).toBe(before + 1)
  })

  it('席位停用、无权限、查无此席与空输入分别给出可操作的原因', async () => {
    operatorSeat.value = ''
    const { wrapper } = await render()
    mockedList.mockResolvedValue(boardOf([pendingReport()]))
    await wrapper.get('[data-testid="field-refresh"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="field-row"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="seat-confirm"]').trigger('submit')
    expect(wrapper.get('[data-testid="seat-error"]').text()).toBe('请输入席位编号（例如 duty01）。')

    mockedLookupSeat.mockResolvedValueOnce({ operator_id: 'gone', display_name: null, role: null, active: false })
    await wrapper.get('[data-testid="seat-input"]').setValue('gone')
    await wrapper.get('[data-testid="seat-confirm"]').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-testid="seat-error"]').text()).toBe('席位不存在或已停用：gone')
    expect(operatorSeat.value).toBe('')

    mockedLookupSeat.mockResolvedValueOnce({ operator_id: 'viewer', display_name: null, role: null, active: true })
    await wrapper.get('[data-testid="seat-input"]').setValue('viewer')
    await wrapper.get('[data-testid="seat-confirm"]').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-testid="seat-error"]').text()).toBe('该席位没有值班签批权限（需要值班员及以上）。')

    mockedLookupSeat.mockResolvedValueOnce({ operator_id: null, display_name: null, role: null, active: null })
    await wrapper.get('[data-testid="seat-input"]').setValue('nobody')
    await wrapper.get('[data-testid="seat-confirm"]').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-testid="seat-error"]').text()).toBe('未找到席位：nobody')
  })

  it('待核签工单不在运行引擎里时只说明原因，不给签批按钮', async () => {
    const stale = pendingReport({
      review: review({
        required: true,
        state: 'pending',
        instance_id: 'wfi_review_old',
        node_id: 'review_1',
        pending_node: 'review_1',
        instance_status: 'awaiting_human',
        why: ['上报文本未写明等级'],
        can_decide: false,
        reason: '核签工单当前不在运行引擎中（可能已随实例轮转淘汰），无法在此签批。',
      }),
    })
    mockedList.mockResolvedValue(boardOf([stale]))
    const { wrapper } = await render()
    await wrapper.get('[data-testid="field-row"]').trigger('click')
    expect(wrapper.get('[data-testid="review-blocked"]').text()).toContain('不在运行引擎中')
    expect(wrapper.find('[data-testid="review-actions"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="review-seat"]').exists()).toBe(false)
  })

  it('缺少核签单与台账不可读分别显示原因与工单号', async () => {
    const missing = pendingReport({
      status: 'review_unavailable',
      status_label: '待核实 · 无核签单',
      review: review({
        required: true,
        state: 'missing',
        instance_id: 'wfi_review_gone',
        reason: '未找到核签工单记录（可能已随实例轮转淘汰或未写入持久层）',
        why: ['缺少阈值触发证据'],
      }),
    })
    mockedList.mockResolvedValue(boardOf([missing]))
    const { wrapper } = await render()
    expect(wrapper.get('[data-testid="row-status"]').text()).toBe('待核实 · 无核签单')
    expect(wrapper.get('[data-testid="field-view"]').text()).toContain('1 条待核实信息缺少可用核签单')
    await wrapper.get('[data-testid="field-row"]').trigger('click')
    expect(wrapper.get('[data-testid="review-problem"]').text()).toContain('未找到核签工单记录')
    expect(wrapper.get('[data-testid="review-problem"]').text()).toContain('wfi_review_gone')
    expect(wrapper.find('[data-testid="review-actions"]').exists()).toBe(false)
  })
})

describe('补充信息', () => {
  function supplement(id: string, author: string, note: string): FieldReportSupplementDto {
    return { supplement_id: id, author, note, created_at: STAMP }
  }

  it('默认带出当前席位为补充人；校验长度后追加，成功回填清单与详情', async () => {
    operatorSeat.value = 'duty01'
    const original = report()
    const updated = report({ supplements: [supplement('sup_0123456789ab', 'duty01', '已到现场复核，新增渗水点')] })
    mockedList.mockResolvedValue(boardOf([original]))
    mockedAddSupplement.mockResolvedValue(updated)
    const { wrapper } = await render()
    await wrapper.get('[data-testid="field-row"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="supplement-empty"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="supplement-author"]').element).toHaveProperty('value', 'duty01')

    await wrapper.get('[data-testid="supplement-author"]').setValue('')
    await wrapper.get('[data-testid="supplement-form"]').trigger('submit')
    expect(wrapper.get('[data-testid="supplement-error"]').text()).toBe('补充人需为 2 至 64 个字符。')

    await wrapper.get('[data-testid="supplement-author"]').setValue('duty01')
    await wrapper.get('[data-testid="supplement-note"]').setValue('x')
    await wrapper.get('[data-testid="supplement-form"]').trigger('submit')
    expect(wrapper.get('[data-testid="supplement-error"]').text()).toBe('补充内容需为 2 至 500 个字符。')
    expect(mockedAddSupplement).not.toHaveBeenCalled()

    await wrapper.get('[data-testid="supplement-note"]').setValue('  已到现场复核，新增渗水点  ')
    await wrapper.get('[data-testid="supplement-form"]').trigger('submit')
    await flushPromises()
    expect(mockedAddSupplement).toHaveBeenCalledWith('rpt_0123456789abcdef', {
      author: 'duty01',
      note: '已到现场复核，新增渗水点',
    })
    expect(wrapper.get('[data-testid="supplement-notice"]').text()).toBe('补充信息已追加。')
    expect(wrapper.get('[data-testid="supplement-item"]').text()).toContain('已到现场复核，新增渗水点')
    expect(wrapper.get('[data-testid="supplement-item"]').text()).toContain('duty01')
    expect(wrapper.get('[data-testid="supplement-note"]').element).toHaveProperty('value', '')
  })

  it('404 / 409 / 503 分别给出可操作提示，404 还会重读清单', async () => {
    operatorSeat.value = 'duty01'
    mockedList.mockResolvedValue(boardOf([report()]))
    const { wrapper } = await render()
    await wrapper.get('[data-testid="field-row"]').trigger('click')
    await wrapper.get('[data-testid="supplement-note"]').setValue('现场复核补充')

    const before = mockedList.mock.calls.length
    mockedAddSupplement.mockRejectedValueOnce(new FieldReportApiError(404, '现场信息不存在。'))
    await wrapper.get('[data-testid="supplement-form"]').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-testid="supplement-error"]').text()).toBe('这条现场信息已不存在，可能已被清理。')
    expect(mockedList.mock.calls.length).toBe(before + 1)

    mockedAddSupplement.mockRejectedValueOnce(new FieldReportApiError(409, '该上报的补充已达到上限（200 条）。'))
    await wrapper.get('[data-testid="supplement-form"]').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-testid="supplement-error"]').text()).toBe('该上报的补充已达到上限（200 条）。')

    mockedAddSupplement.mockRejectedValueOnce(new FieldReportApiError(503, '现场信息台账暂不可用。'))
    await wrapper.get('[data-testid="supplement-form"]').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-testid="supplement-error"]').text()).toBe('现场信息台账暂不可用，补充未提交，请稍后重试。')
  })

  it('离线时禁用提交按钮，硬触发提交也会被拦下并说明原因', async () => {
    operatorSeat.value = 'duty01'
    mockedList.mockResolvedValue(boardOf([report()]))
    const { wrapper } = await render()
    await wrapper.get('[data-testid="field-row"]').trigger('click')
    await wrapper.get('[data-testid="supplement-note"]').setValue('现场复核补充')

    window.dispatchEvent(new Event('offline'))
    await nextTick()
    expect(wrapper.get('[data-testid="field-offline"]').text()).toContain('离线状态')
    expect(wrapper.get('[data-testid="supplement-submit"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="field-refresh"]').attributes('disabled')).toBeDefined()

    await wrapper.get('[data-testid="supplement-form"]').trigger('submit')
    expect(wrapper.get('[data-testid="supplement-error"]').text()).toBe('当前处于离线状态，恢复联网后再提交补充。')
    expect(mockedAddSupplement).not.toHaveBeenCalled()

    mockedList.mockClear()
    window.dispatchEvent(new Event('online'))
    await flushPromises()
    expect(wrapper.find('[data-testid="field-offline"]').exists()).toBe(false)
    expect(mockedList).toHaveBeenCalled()
  })
})

describe('加载、刷新与提示', () => {
  it('内存台账如实提示重启清空', async () => {
    mockedList.mockResolvedValue(boardOf([report()], { persistent: false }))
    const { wrapper } = await render()
    expect(wrapper.get('[data-testid="field-persistent-note"]').text()).toContain('重启后清空')
  })

  it('首屏 503 给出重试入口，更新时间如实说尚未读取，重试成功后清单出现', async () => {
    mockedList.mockRejectedValueOnce(new FieldReportApiError(503, '现场信息台账暂不可用。')).mockResolvedValue(boardOf([report()]))
    const { wrapper } = await render()
    expect(wrapper.get('[data-testid="field-load-error"]').text()).toContain('现场信息台账暂不可用，请稍后重试。')
    expect(wrapper.get('[data-testid="field-freshness"]').text()).toBe('尚未读取到现场信息，暂无更新时间')
    await wrapper.get('[data-testid="field-load-error"] button').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="field-load-error"]').exists()).toBe(false)
    expect(wrapper.findAll('[data-testid="field-row"]')).toHaveLength(1)
    expect(wrapper.get('[data-testid="field-freshness"]').text()).toContain('更新于')
  })

  it('刷新失败时保留上次读取结果，并标明是上次结果', async () => {
    mockedList.mockResolvedValueOnce(boardOf([report()])).mockRejectedValueOnce(new Error('network down'))
    const { wrapper } = await render()
    expect(wrapper.findAll('[data-testid="field-row"]')).toHaveLength(1)
    await wrapper.get('[data-testid="field-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="field-stale"]').text()).toContain('现场信息读取失败，请检查后端连接后重试。')
    expect(wrapper.get('[data-testid="field-stale"]').text()).toContain('当前显示的是上次读取结果')
    expect(wrapper.findAll('[data-testid="field-row"]')).toHaveLength(1)
  })

  it('每 15 秒自刷一次，离开页面就停表', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const { wrapper } = await render()
    const first = mockedList.mock.calls.length
    await vi.advanceTimersByTimeAsync(15_000)
    await flushPromises()
    expect(mockedList.mock.calls.length).toBeGreaterThan(first)
    wrapper.unmount()
    const atUnmount = mockedList.mock.calls.length
    await vi.advanceTimersByTimeAsync(60_000)
    expect(mockedList.mock.calls.length).toBe(atUnmount)
  })
})

describe('人工上报入口与移动端', () => {
  it('打开上报弹窗带入选中的区划、默认上报人与区划目录；提交后静默刷新', async () => {
    operatorSeat.value = 'duty01'
    mockedList.mockResolvedValue(boardOf([report()]))
    const { wrapper } = await render('/field?region=540402')
    await wrapper.get('[data-testid="field-report-open"]').trigger('click')
    await nextTick()
    const form = wrapper.findComponent({ name: 'ReportForm' })
    expect(form.exists()).toBe(true)
    expect(form.props('initialRegionCode')).toBe('540402')
    expect(form.props('initialReporter')).toBe('duty01')
    expect(form.props('regionDirectory')).toHaveLength(2)

    mockedList.mockClear()
    form.vm.$emit('submitted')
    await flushPromises()
    expect(mockedList).toHaveBeenCalled()
  })

  it('在本页上报回执点「查看现场信息」时弹窗自动收起，露出详情', async () => {
    mockedList.mockResolvedValue(boardOf([pendingReport()]))
    const { wrapper, router } = await render()
    await wrapper.get('[data-testid="field-report-open"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="report-form-stub"]').exists()).toBe(true)

    await router.push('/field?report=rpt_aaaaaaaaaaaaaaaa')
    await flushPromises()
    expect(wrapper.find('[data-testid="report-form-stub"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="field-detail"]').exists()).toBe(true)
  })

  it('窄屏选中后隐藏列表、滚动对齐到详情顶部；返回清掉选中、对齐回列表', async () => {
    stubMatchMedia(true)
    const scrolled: HTMLElement[] = []
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      value(this: HTMLElement) { scrolled.push(this) },
      configurable: true,
      writable: true,
    })
    try {
      mockedList.mockResolvedValue(boardOf([report(), pendingReport()]))
      const { wrapper, router } = await render()
      expect(wrapper.findAll('[data-testid="field-row"]')).toHaveLength(2)
      await wrapper.get('[data-testid="field-row"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="field-list"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="field-detail"]').exists()).toBe(true)
      expect(router.currentRoute.value.query.report).toBe('rpt_0123456789abcdef')
      expect(scrolled.at(-1)?.getAttribute('data-testid')).toBe('field-detail')

      await wrapper.get('[data-testid="field-back"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="field-detail"]').exists()).toBe(false)
      expect(wrapper.findAll('[data-testid="field-row"]')).toHaveLength(2)
      expect(router.currentRoute.value.query.report).toBeUndefined()
      expect(scrolled.at(-1)?.getAttribute('aria-label')).toBe('现场信息清单')
    } finally {
      Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView')
    }
  })
})
