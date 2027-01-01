import { flushPromises, mount } from '@vue/test-utils'
import { message } from 'ant-design-vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { OverviewCounty } from '@/api/overview'
import type { ReportOutcomeDto } from '@/api/reports'
import { REPORT_LIMITS, ReportApiError, reportsApi } from '@/api/reports'
import ReportForm from '@/components/reports/ReportForm.vue'

vi.mock('@/api/reports', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/reports')>()
  return { ...actual, reportsApi: { submit: vi.fn() } }
})

const mockedSubmit = vi.mocked(reportsApi.submit)

/** 只替到"表单用到什么"的程度：双向绑定的输入、标签的文案、警示的有无。 */
const STUBS = {
  RouterLink: {
    name: 'RouterLink',
    props: ['to'],
    template: '<a :data-path="to.path ?? to" :data-query="JSON.stringify(to.query ?? {})"><slot /></a>',
  },
  'a-alert': {
    name: 'AAlert',
    props: ['message', 'description', 'type', 'showIcon', 'banner'],
    template: '<div class="alert">{{ message }}｜{{ description }}</div>',
  },
  'a-form': { name: 'AForm', props: ['layout'], template: '<form class="form"><slot /></form>' },
  'a-form-item': { name: 'AFormItem', props: ['label'], template: '<div class="form-item"><span class="label">{{ label }}</span><slot /></div>' },
  'a-row': { name: 'ARow', props: ['gutter'], template: '<div class="row"><slot /></div>' },
  'a-col': { name: 'ACol', props: ['span'], template: '<div class="col"><slot /></div>' },
  'a-space': { name: 'ASpace', props: ['size', 'wrap'], template: '<div class="space"><slot /></div>' },
  'a-tag': { name: 'ATag', props: ['color'], template: '<span class="tag" :data-color="color"><slot /></span>' },
  'a-button': {
    name: 'AButton',
    props: ['loading', 'type', 'disabled'],
    template: '<button class="button" :disabled="disabled"><slot /></button>',
  },
  'a-input': {
    name: 'AInput',
    props: ['value', 'placeholder'],
    emits: ['update:value'],
    template: '<input class="input" :value="value" @input="$emit(\'update:value\', $event.target.value)" />',
  },
  'a-textarea': {
    name: 'ATextarea',
    props: ['value', 'rows'],
    emits: ['update:value'],
    template: '<textarea class="textarea" :value="value" @input="$emit(\'update:value\', $event.target.value)"></textarea>',
  },
  'a-input-number': {
    name: 'AInputNumber',
    props: ['value', 'step'],
    emits: ['update:value'],
    template:
      '<input class="number" type="number" :value="value" @input="$emit(\'update:value\', $event.target.value === \'\' ? null : Number($event.target.value))" />',
  },
}

function outcome(overrides: Partial<ReportOutcomeDto> = {}): ReportOutcomeDto {
  return {
    report: { reporter: '巡护员扎西', region_code: '540121', location: null },
    parse: {
      text: '24小时累计降雨95毫米，沟道泥位抬升1.2米',
      hazard_type: 'debris_flow',
      region_code: '540121',
      risk_level: 1,
      confidence: 0.93,
      decided_by: 'rule',
      needs_review: false,
      entities: [],
      metrics: [],
      reported_people: 300,
      trigger_hits: [],
      legs: [
        { leg: 'rule', hazard_type: 'debris_flow', risk_level: 1, confidence: 0.93, rationale: '降雨阈值命中 R-RAIN-1', refs: [], used: true },
        { leg: 'rule_declared', hazard_type: 'debris_flow', risk_level: null, confidence: 0, rationale: '上报文本未写明等级', refs: [], used: false },
        { leg: 'retrieval', hazard_type: 'debris_flow', risk_level: null, confidence: 0.2, rationale: '同灾种佐证 2 条', refs: [], used: false },
        { leg: 'llm', hazard_type: null, risk_level: null, confidence: 0, rationale: 'LLM 未配置，裁决腿缺席', refs: [], used: false },
      ],
      conflicts: [],
      degradations: [],
      evidence: [],
    },
    human_review_required: false,
    review: null,
    intake_seconds: 0.412,
    chain: {
      trace_id: 'tr_1',
      event_id: 'ev_1',
      ok: true,
      acted: true,
      stages: [{ name: 'perceive', mode: 'local', ok: true, latency_ms: 1, note: '上报文本判定（非遥测读数）' }],
      risk: null,
      task_units: ['stu_1', 'stu_2'],
      warning_id: 'wrn_1',
      errors: [],
      degradations: [],
      reference_cases: [],
      context_docs: [],
    },
    ...overrides,
  }
}

async function renderForm(props: Record<string, unknown> = {}) {
  const wrapper = mount(ReportForm, { props, global: { stubs: STUBS } })
  await flushPromises()
  return wrapper
}

function byTestid(wrapper: ReturnType<typeof mount>, id: string) {
  return wrapper.find(`[data-testid="${id}"]`)
}

async function fill(wrapper: ReturnType<typeof mount>, values: Record<string, string>) {
  for (const [testid, value] of Object.entries(values)) {
    await wrapper.find(`[data-testid="${testid}"]`).setValue(value)
  }
}

beforeEach(() => {
  mockedSubmit.mockReset()
})

describe('上报表单发出去的就是后端声明过的那几个键', () => {
  it('空白提示与空坐标不带键', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '巡护员扎西', 'field-region': '540121', 'field-note': '沟道泥位抬升 1.2 米' })
    mockedSubmit.mockResolvedValue(outcome())
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(mockedSubmit).toHaveBeenCalledWith({ reporter: '巡护员扎西', region_code: '540121', note: '沟道泥位抬升 1.2 米' })
  })

  it('灾种提示有值才带，经纬度成对才带', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, {
      'field-reporter': '村民',
      'field-region': '540200',
      'field-note': '发生泥石流，请求红色预警',
      'field-hazard-hint': '泥石流',
      'field-lat': '29.65',
      'field-lon': '91.13',
    })
    mockedSubmit.mockResolvedValue(outcome())
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(mockedSubmit).toHaveBeenCalledWith({
      reporter: '村民',
      region_code: '540200',
      note: '发生泥石流，请求红色预警',
      hazard_hint: '泥石流',
      lat: 29.65,
      lon: 91.13,
    })
  })

  it('只填半边坐标时如实说明"后端按未定位处理"，而不是悄悄丢掉', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540200', 'field-note': '发生泥石流迹象', 'field-lat': '29.65' })
    mockedSubmit.mockResolvedValue(outcome())
    expect(byTestid(wrapper, 'coordinate-warning').text()).toContain('按「未定位」处理')
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    const sent = mockedSubmit.mock.calls[0]?.[0] as unknown as Record<string, unknown>
    expect(sent).not.toHaveProperty('lat')
    expect(sent).not.toHaveProperty('lon')
  })

  it('初始区划与名义由外层页面带进来（监测页当前筛选、助手页当前名义）', async () => {
    const wrapper = await renderForm({ initialRegionCode: '540121', initialReporter: '值班员' })
    expect((byTestid(wrapper, 'field-region').element as HTMLInputElement).value).toBe('540121')
    expect((byTestid(wrapper, 'field-reporter').element as HTMLInputElement).value).toBe('值班员')
  })

  it('提交成功后把回执抛给上层，并留下链路号', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '坡面裂缝加宽' })
    mockedSubmit.mockResolvedValue(outcome())
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('submitted')?.[0]?.[0]).toMatchObject({ intake_seconds: 0.412 })
    expect(byTestid(wrapper, 'outcome-chain').text()).toContain('tr_1')
  })
})

describe('上报回执与原始依据', () => {
  async function rendered(seeded: ReportOutcomeDto) {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升' })
    mockedSubmit.mockResolvedValue(seeded)
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    return wrapper
  }

  it('受理后只滚动弹窗，回执传递真实处置链，返回后可再次查看且不重复提交', async () => {
    const toast = vi.spyOn(message, 'success')
    const wrap = document.createElement('div')
    wrap.className = 'ant-modal-wrap'
    const body = wrap.appendChild(document.createElement('div'))
    body.className = 'ant-modal-body'
    document.body.appendChild(wrap)
    const wrapper = mount(ReportForm, {
      attachTo: body,
      global: { stubs: STUBS },
      slots: { 'receipt-actions': '<template #receipt-actions="{ chain }"><button data-testid="explain">{{ chain.trace_id }} {{ chain.warning_id }}</button></template>' },
    })
    try {
      wrap.scrollTop = 35
      body.scrollTop = 100
      await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升' })
      mockedSubmit.mockResolvedValue(outcome())
      await byTestid(wrapper, 'report-submit').trigger('click')
      await flushPromises()
      expect(toast).not.toHaveBeenCalled()
      expect(body.scrollTop).toBe(0)
      expect(wrap.scrollTop).toBe(0)
      expect(document.activeElement).toBe(byTestid(wrapper, 'report-outcome').element)
      expect(byTestid(wrapper, 'report-fields').isVisible()).toBe(false)
      expect(byTestid(wrapper, 'explain').text()).toBe('tr_1 wrn_1')
      expect(byTestid(wrapper, 'outcome-chain').findAll('dt').map(item => item.text())).toEqual(['链路', '预警', '任务', '感知'])
      await byTestid(wrapper, 'report-reset').trigger('click')
      expect(byTestid(wrapper, 'report-fields').isVisible()).toBe(true)
      expect(byTestid(wrapper, 'report-submit').attributes('disabled')).toBeDefined()
      await byTestid(wrapper, 'report-reopen').trigger('click')
      expect(byTestid(wrapper, 'report-outcome').exists()).toBe(true)
      expect(mockedSubmit).toHaveBeenCalledTimes(1)
    } finally {
      toast.mockRestore()
      wrapper.unmount()
      wrap.remove()
    }
  })

  it('处置和定级的降级原因分开显示，原始依据默认收起，未定级不会显示成零级', async () => {
    const seeded = outcome()
    seeded.chain.degradations = ['研判超时，使用本地规则']
    seeded.parse.degradations = ['缺少参考资料']
    const wrapper = await rendered(seeded)
    expect(byTestid(wrapper, 'chain-degradations').text()).toContain('研判超时，使用本地规则')
    expect(byTestid(wrapper, 'outcome-degradations').text()).toContain('缺少参考资料')
    const details = byTestid(wrapper, 'outcome-legs')
    expect(details.attributes('open')).toBeUndefined()
    await details.find('summary').trigger('click')
    expect(details.attributes('open')).toBeDefined()
    expect(byTestid(wrapper, 'leg-llm').text()).toContain('未定级')
    expect(byTestid(wrapper, 'leg-llm').text()).not.toContain('等级 未给出等级')
  })

  it('等级 + 置信 + 定级来源 + 核签徽标都在', async () => {
    const wrapper = await rendered(outcome())
    expect(byTestid(wrapper, 'outcome-level').text()).toContain('红色')
    expect(byTestid(wrapper, 'outcome-level').text()).toContain('1 级')
    expect(byTestid(wrapper, 'outcome-confidence').text()).toContain('93%')
    expect(byTestid(wrapper, 'outcome-decided-by').text()).toContain('规则词表（阈值命中）')
    expect(byTestid(wrapper, 'outcome-review').text()).toBe('无需人工核签')
    expect(byTestid(wrapper, 'outcome-hazard').text()).toBe('泥石流')
  })

  it('每一路各自的结论都在，采纳与未采纳分得开', async () => {
    const wrapper = await rendered(outcome())
    expect(wrapper.findAll('[data-testid^="leg-"]')).toHaveLength(4)
    expect(byTestid(wrapper, 'leg-rule').text()).toContain('采纳')
    expect(byTestid(wrapper, 'leg-rule').text()).toContain('降雨阈值命中 R-RAIN-1')
    expect(byTestid(wrapper, 'leg-llm').text()).toContain('未采纳')
    expect(byTestid(wrapper, 'leg-llm').text()).toContain('LLM 未配置，裁决腿缺席')
  })

  it('申报值定级时：来源写"申报"，核签徽标转红，降级说明照后端原文列出来', async () => {
    const seeded = outcome()
    seeded.parse.decided_by = 'rule_declared'
    seeded.parse.confidence = 0.5
    seeded.human_review_required = true
    seeded.parse.degradations = ['等级来自上报人申报值而非阈值命中，转人工核签']
    const wrapper = await rendered(seeded)
    expect(byTestid(wrapper, 'outcome-decided-by').text()).toContain('申报')
    expect(byTestid(wrapper, 'outcome-review').text()).toBe('需人工核签')
    expect(byTestid(wrapper, 'outcome-review').attributes('data-color')).toBe('red')
    expect(byTestid(wrapper, 'outcome-degradations').text()).toContain('等级来自上报人申报值而非阈值命中，转人工核签')
  })

  it('开出了工单就把工单号、待签节点与三态选项显示出来（签字人得知道去哪儿签）', async () => {
    const seeded = outcome()
    seeded.human_review_required = true
    seeded.review = {
      workflow_id: 'wf_review_1',
      instance_id: 'wfi_01abc',
      status: 'waiting',
      pending_node: 'review',
      options: ['approve', 'adjust', 'reject'],
      decision_endpoint: '/api/v1/workflow/instances/{instance_id}/nodes/{node_id}/decision',
    }
    const wrapper = await rendered(seeded)
    const ticket = byTestid(wrapper, 'outcome-review-ticket').text()
    expect(ticket).toContain('wfi_01abc')
    expect(ticket).toContain('待签节点 review')
    expect(ticket).toContain('approve / adjust / reject')
    expect(ticket).toContain('/api/v1/workflow/instances/')
  })

  it('该核签却没开出工单时，明说"没有工单"而不是留一行空白', async () => {
    const seeded = outcome()
    seeded.human_review_required = true
    seeded.review = null
    const wrapper = await rendered(seeded)
    expect(byTestid(wrapper, 'outcome-review-ticket').text()).toContain('没有开出工单')
  })

  it('无需核签时这一行整个不出现（不给值班员制造假待办）', async () => {
    const wrapper = await rendered(outcome())
    expect(wrapper.find('[data-testid="outcome-review-ticket"]').exists()).toBe(false)
  })

  it('三路都没给出等级时显示"未定级"，不显示成 0 级', async () => {
    const seeded = outcome()
    seeded.parse.risk_level = null
    seeded.parse.decided_by = 'none'
    seeded.parse.confidence = 0
    seeded.parse.degradations = ['三路均未产出等级']
    seeded.human_review_required = true
    seeded.chain.warning_id = null
    const wrapper = await rendered(seeded)
    expect(byTestid(wrapper, 'outcome-level').text()).toBe('未定级')
    expect(byTestid(wrapper, 'outcome-confidence').text()).toContain('0%')
    expect(byTestid(wrapper, 'outcome-chain').findAll('dd')[1]?.text()).toBe('未生成')
  })

  it('规则腿与 LLM 腿的分歧原样摊出，不替后端裁决', async () => {
    const seeded = outcome()
    seeded.parse.conflicts = ['等级分歧：采纳 rule 的 1 级 vs LLM 3 级']
    const wrapper = await rendered(seeded)
    expect(byTestid(wrapper, 'outcome-conflicts').text()).toContain('等级分歧：采纳 rule 的 1 级 vs LLM 3 级')
  })
})

describe('后端拒绝时读后端的话', () => {
  /**
   * 填的是本地放行、后端仍可能判死的形状：本地口径只挡"抄得到的那几条"（长度、模式、区间），
   * 枚举与在册清单这类判据在后端，422 照样会回来——这条测的就是回来之后怎么说。
   */
  it('422 显示后端点名的字段与原文，不换成前端自己的措辞', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-hazard-hint': '泥石流', 'field-note': '沟道泥位抬升 1.2 米' })
    mockedSubmit.mockRejectedValue(
      new ReportApiError(422, 'Request failed with status code 422', {
        detail: [{ loc: ['body', 'hazard_hint'], msg: "Input should be 'debris_flow' or 'flood'", type: 'enum' }],
      }),
    )
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    const shown = byTestid(wrapper, 'report-error').text()
    // 规则原文照抄（那是后端口径），字段名换成页面上的叫法：值班员不必先做一次中英对照
    expect(shown).toContain("灾种提示（hazard_hint）：Input should be 'debris_flow' or 'flood'")
    expect(byTestid(wrapper, 'report-outcome').exists()).toBe(false)
  })

  it('分析服务不可用时明确说明上报未提交', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升' })
    mockedSubmit.mockRejectedValue(new ReportApiError(503, '任务解析服务未装配', { detail: { code: 'E_PARSER_UNAVAILABLE', message: '任务解析服务未装配' } }))
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(byTestid(wrapper, 'report-unavailable').text()).toContain('险情分析服务暂不可用，上报未提交')
    expect(byTestid(wrapper, 'report-error').exists()).toBe(false)
  })

  /**
   * 一句错误里出现两个 HTTP 码，读的人会以为是两次故障。
   *
   * 客户端构造期已经把码与原因写进 message（`上报接口调用失败（HTTP 0）：timeout…`），
   * 表单再冠一句"上报失败："就重复了。超时这一头尤其常见——它连响应体都没有。
   */
  it('非 422 的失败不套两层前缀', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升' })
    mockedSubmit.mockRejectedValue(new ReportApiError(0, '上报接口调用失败（HTTP 0）：timeout of 20000ms exceeded', undefined))
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    const shown = byTestid(wrapper, 'report-error').text()
    expect(shown).toBe('上报接口调用失败（HTTP 0）：timeout of 20000ms exceeded')
    expect(shown.match(/HTTP 0/g)).toHaveLength(1)
  })

  /**
   * 受理成功后正文留在框里，再点一次就又发了一条。
   *
   * 真机连点的实测：`POST /api/v1/reports` 从 1 变 2，两条链路、两条预警——
   * 同一条险情对公众发两遍预警不是"多一次保险"，是重复告警。
   * 判重按「区划 + 正文」：换个县说同一句话是另一条险情，得能报。
   */
  it('连点只发一次，处置未完成也保留回执和草稿', async () => {
    const wrapper = await renderForm({ initialRegionCode: '540121', initialReporter: '值班员' })
    const note = byTestid(wrapper, 'field-note')
    await note.setValue('沟道泥位抬升')
    const result = outcome()
    result.chain.ok = false
    mockedSubmit.mockResolvedValue(result)
    const button = byTestid(wrapper, 'report-submit')
    await Promise.all([button.trigger('click'), button.trigger('click')])
    await flushPromises()
    expect(mockedSubmit).toHaveBeenCalledTimes(1)
    expect(byTestid(wrapper, 'report-outcome').text()).toContain('已受理，处置未完成')
    await byTestid(wrapper, 'report-reset').trigger('click')
    expect((note.element as HTMLTextAreaElement).value).toBe('沟道泥位抬升')
    expect(button.attributes('disabled')).toBeDefined()
  })

  it('同一条区划 + 正文受理后再点不重复发，改动正文才放行', async () => {
    const wrapper = await renderForm()
    mockedSubmit.mockResolvedValue(outcome())
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升 1.2 米' })
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(mockedSubmit).toHaveBeenCalledTimes(1)

    await byTestid(wrapper, 'report-reset').trigger('click')
    const submit = byTestid(wrapper, 'report-submit')
    expect(submit.attributes('disabled')).toBeDefined()
    expect(byTestid(wrapper, 'duplicate-warning').text()).toContain('重复预警')
    await submit.trigger('click')
    await flushPromises()
    expect(mockedSubmit).toHaveBeenCalledTimes(1)

    await byTestid(wrapper, 'field-note').setValue('沟道泥位抬升 1.5 米')
    await flushPromises()
    expect(byTestid(wrapper, 'report-submit').attributes('disabled')).toBeUndefined()
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(mockedSubmit).toHaveBeenCalledTimes(2)
  })

  /**
   * 四个空格不是"一条正文"。
   *
   * 真机在正文里敲空格：`min_length=4` 放它过去，一路走到解析腿才被
   * `ValueError("待解析文本为空")` 拦下——那是个裸 ValueError，界面上就是
   * HTTP 500 + "Internal Server Error"。现在前端不发这一条，后端也同步裁剪。
   */
  it('正文只有空格时不发请求，并把原因说在错误行里', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '    ' })
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(mockedSubmit).not.toHaveBeenCalled()
    expect(byTestid(wrapper, 'report-error').text()).toContain('请输入 4 至 2000 字')
  })

  it('区划代码写成小写时不发请求，就地按后端口径说明', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '54012a', 'field-note': '沟道泥位抬升' })
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(mockedSubmit).not.toHaveBeenCalled()
    expect(byTestid(wrapper, 'report-error').text()).toContain('区划代码「54012a」')
  })

  /**
   * 拦下来之后，屏幕上不能还挂着上一条的回执。
   *
   * 真机顺序是：提交一条合法的（出红色预警）→ 改坏区划 → 再提交。本地拦下那一
   * 只写了错误行、没收回执，页面上同时存在"链路 trc_… ｜ 预警 wrn_…"和
   * "这一条没有发出去"——前一句看着就像刚提交这条的下落。
   */
  it('被本地拦下时上一条回执一起收掉，错误行不跟旧回执并存', async () => {
    const wrapper = await renderForm()
    mockedSubmit.mockResolvedValue(outcome())
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升' })
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(byTestid(wrapper, 'report-outcome').exists()).toBe(true)

    await byTestid(wrapper, 'report-reset').trigger('click')
    await byTestid(wrapper, 'field-region').setValue('54012a')
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(mockedSubmit).toHaveBeenCalledTimes(1)
    expect(byTestid(wrapper, 'report-outcome').exists()).toBe(false)
    expect(byTestid(wrapper, 'report-error').text()).toContain('请输入 6 至 24 位大写字母或数字')
  })

  /** 正文是唯一可能写很长的格子：标题里那句"4..2000 字"看不见余量，撞线要自己说。 */
  it('正文字数条随输入变化，撞满上限时改口', async () => {
    const wrapper = await renderForm()
    expect(byTestid(wrapper, 'note-count').text()).toContain(`0 / ${REPORT_LIMITS.note.max}`)
    await byTestid(wrapper, 'field-note').setValue('沟道泥位抬升')
    expect(byTestid(wrapper, 'note-count').text()).toContain(`6 / ${REPORT_LIMITS.note.max}`)
    await byTestid(wrapper, 'field-note').setValue('泥'.repeat(REPORT_LIMITS.note.max))
    const full = byTestid(wrapper, 'note-count')
    expect(full.text()).toContain('已达上限')
    expect(full.classes()).toContain('report-note__count--full')
  })

  it('发出去的是裁过首尾空白的文本', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '  村民  ', 'field-region': ' 540121 ', 'field-note': '\n 沟道泥位抬升 \n' })
    mockedSubmit.mockResolvedValue(outcome())
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(mockedSubmit.mock.calls[0]?.[0]).toMatchObject({
      reporter: '村民',
      region_code: '540121',
      note: '沟道泥位抬升',
    })
  })

  it('灾种提示只有空格时不带键（后端按"未填"处理）', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升', 'field-hazard-hint': '   ' })
    mockedSubmit.mockResolvedValue(outcome())
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(Object.keys(mockedSubmit.mock.calls[0]?.[0] ?? {})).not.toContain('hazard_hint')
  })

  it('后端不可达时给状态说明，不假装已提交', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升' })
    mockedSubmit.mockRejectedValue(new ReportApiError(0, 'connect ECONNREFUSED'))
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(byTestid(wrapper, 'report-error').text()).toContain('connect ECONNREFUSED')
    expect(byTestid(wrapper, 'report-outcome').exists()).toBe(false)
  })

  it('清空回执后不留上一次的错误痕迹', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升' })
    mockedSubmit.mockRejectedValueOnce(new ReportApiError(0, 'connect ECONNREFUSED')).mockResolvedValue(outcome())
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(byTestid(wrapper, 'report-error').exists()).toBe(true)
    await byTestid(wrapper, 'report-reset').trigger('click')
    await flushPromises()
    expect(byTestid(wrapper, 'report-error').exists()).toBe(false)
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(byTestid(wrapper, 'report-outcome').exists()).toBe(true)
    expect(byTestid(wrapper, 'report-error').exists()).toBe(false)
  })
})

function county(overrides: Partial<OverviewCounty> & { code: string; name: string }): OverviewCounty {
  return { prefecture: '林芝市', latitude: 29.65, longitude: 94.36, code_conflict: false, archive: null, ...overrides }
}

async function withGeolocation<T>(geolocation: unknown, run: () => Promise<T> | T): Promise<T> {
  Object.defineProperty(window.navigator, 'geolocation', { value: geolocation, configurable: true })
  try {
    return await run()
  } finally {
    Reflect.deleteProperty(window.navigator, 'geolocation')
  }
}

describe('区划目录与灾种快选', () => {
  it('没有区划目录时不渲染下拉；有目录时选县区写入区划代码，手动输入也回显县区名', async () => {
    const plain = await renderForm()
    expect(byTestid(plain, 'field-region-select').exists()).toBe(false)

    const wrapper = await renderForm({
      regionDirectory: [county({ code: '540402', name: '巴宜区' }), county({ code: '540424', name: '波密县', code_conflict: true })],
    })
    const select = byTestid(wrapper, 'field-region-select')
    expect(select.findAll('option').map(option => option.text())).toEqual([
      '手动填写区划代码',
      '巴宜区 · 林芝市（540402）',
      '波密县 · 林芝市（540424）',
    ])
    await select.setValue('540402')
    expect((byTestid(wrapper, 'field-region').element as HTMLInputElement).value).toBe('540402')
    expect(byTestid(wrapper, 'field-region-selected').text()).toBe('巴宜区 · 林芝市')

    await select.setValue('540424')
    expect(byTestid(wrapper, 'field-region-selected').text()).toContain('重名冲突')

    await byTestid(wrapper, 'field-region').setValue('540402')
    expect(byTestid(wrapper, 'field-region-selected').text()).toContain('巴宜区')
    expect((select.element as HTMLSelectElement).value).toBe('540402')

    await byTestid(wrapper, 'field-region').setValue('999999')
    expect(byTestid(wrapper, 'field-region-selected').exists()).toBe(false)
    expect((select.element as HTMLSelectElement).value).toBe('')
  })

  it('灾种快选写入枚举值，框里显示中文名、再点取消；写成枚举值时对应快选同步点亮', async () => {
    const wrapper = await renderForm()
    const chip = byTestid(wrapper, 'hazard-chip-debris_flow')
    expect(chip.attributes('aria-pressed')).toBe('false')
    await chip.trigger('click')
    expect(chip.attributes('aria-pressed')).toBe('true')
    expect((byTestid(wrapper, 'field-hazard-hint').element as HTMLInputElement).value).toBe('泥石流')

    await chip.trigger('click')
    expect(chip.attributes('aria-pressed')).toBe('false')
    expect((byTestid(wrapper, 'field-hazard-hint').element as HTMLInputElement).value).toBe('')

    await byTestid(wrapper, 'field-hazard-hint').setValue('rockfall')
    expect(byTestid(wrapper, 'hazard-chip-rockfall').attributes('aria-pressed')).toBe('true')
    expect((byTestid(wrapper, 'field-hazard-hint').element as HTMLInputElement).value).toBe('崩塌危岩')
  })

  it('快选后提交带的是后端认的枚举值，不是中文名', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540402', 'field-note': '坡面裂缝加宽，局部掉块' })
    await byTestid(wrapper, 'hazard-chip-landslide').trigger('click')
    mockedSubmit.mockResolvedValue(outcome())
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(mockedSubmit).toHaveBeenCalledWith(expect.objectContaining({ hazard_hint: 'landslide' }))
  })
})

describe('使用当前定位', () => {
  it('定位成功把经纬度保留 6 位填入，并提示核对', async () => {
    await withGeolocation(
      { getCurrentPosition: (success: (position: unknown) => void) => success({ coords: { longitude: 94.36123456, latitude: 29.65432149 } }) },
      async () => {
        const wrapper = await renderForm()
        await byTestid(wrapper, 'field-geolocate').trigger('click')
        expect((byTestid(wrapper, 'field-lon').element as HTMLInputElement).value).toBe('94.361235')
        expect((byTestid(wrapper, 'field-lat').element as HTMLInputElement).value).toBe('29.654321')
        expect(byTestid(wrapper, 'geo-status').text()).toBe('已填入当前定位，请核对经纬度是否与现场一致。')
        expect(byTestid(wrapper, 'geo-status').classes()).not.toContain('failed')
        expect(byTestid(wrapper, 'coordinate-warning').exists()).toBe(false)
      },
    )
  })

  it('权限被拒绝与信号弱超时分开说，失败态有标记', async () => {
    await withGeolocation(
      { getCurrentPosition: (_success: unknown, error: (failure: unknown) => void) => error({ code: 1 }) },
      async () => {
        const wrapper = await renderForm()
        await byTestid(wrapper, 'field-geolocate').trigger('click')
        expect(byTestid(wrapper, 'geo-status').text()).toBe('定位权限被拒绝，请在浏览器中允许定位，或手动填写经纬度。')
        expect(byTestid(wrapper, 'geo-status').classes()).toContain('failed')
        expect((byTestid(wrapper, 'field-lon').element as HTMLInputElement).value).toBe('')
      },
    )
    await withGeolocation(
      { getCurrentPosition: (_success: unknown, error: (failure: unknown) => void) => error({ code: 3 }) },
      async () => {
        const wrapper = await renderForm()
        await byTestid(wrapper, 'field-geolocate').trigger('click')
        expect(byTestid(wrapper, 'geo-status').text()).toBe('暂时无法获取定位（信号弱或超时），请手动填写经纬度。')
        expect(byTestid(wrapper, 'geo-status').classes()).toContain('failed')
      },
    )
  })

  it('浏览器不支持定位时明说并让用户手填', async () => {
    Reflect.deleteProperty(window.navigator, 'geolocation')
    const wrapper = await renderForm()
    await byTestid(wrapper, 'field-geolocate').trigger('click')
    expect(byTestid(wrapper, 'geo-status').text()).toBe('当前浏览器不支持定位，请手动填写经纬度。')
    expect(byTestid(wrapper, 'geo-status').classes()).toContain('failed')
  })
})

describe('回执里的入账去向', () => {
  it('入账后给出直达现场信息的链接与入账时刻', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升' })
    mockedSubmit.mockResolvedValue(outcome({
      report: {
        reporter: '村民',
        region_code: '540121',
        location: null,
        report_id: 'rpt_0123456789abcdef',
        created_at: '2026-12-01T02:00:00.000Z',
      },
    }))
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    const ledger = byTestid(wrapper, 'outcome-ledger')
    expect(ledger.text()).toContain('查看现场信息 · rpt_0123456789abcdef')
    expect(ledger.text()).toContain('入账 2026-12-01 10:00:00（UTC+8）')
    const link = byTestid(wrapper, 'outcome-ledger-link')
    expect(link.attributes('data-path')).toBe('/field')
    expect(JSON.parse(link.attributes('data-query') ?? '{}')).toEqual({ report: 'rpt_0123456789abcdef' })
  })

  it('台账写入失败时回执照样给受理结论，但明说未进入现场信息清单', async () => {
    const wrapper = await renderForm()
    await fill(wrapper, { 'field-reporter': '村民', 'field-region': '540121', 'field-note': '沟道泥位抬升' })
    mockedSubmit.mockResolvedValue(outcome({
      report: {
        reporter: '村民',
        region_code: '540121',
        location: null,
        report_id: null,
        created_at: null,
        ledger_error: '现场信息台账写入失败',
      },
    }))
    await byTestid(wrapper, 'report-submit').trigger('click')
    await flushPromises()
    expect(byTestid(wrapper, 'report-outcome').text()).toContain('上报已受理')
    expect(byTestid(wrapper, 'outcome-ledger-error').text()).toBe('现场信息台账写入失败，本次上报未进入现场信息清单（不影响受理与处置）。')
    expect(byTestid(wrapper, 'outcome-ledger').exists()).toBe(false)
  })
})
