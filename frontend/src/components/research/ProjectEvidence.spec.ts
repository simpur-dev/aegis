import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { loginAccess, selectProject, startAccess } from '@/api/access'
import * as runs from '@/api/hazardsRuns'
import ReportDocument from './ReportDocument.vue'
import RunEvidence from './RunEvidence.vue'

const runId = 'run_1234567890abcdef'
const profile = {
  enforced: true, operator_id: 'tester', person_id: 'person-one', duty_role: null,
  projects: [
    {project_id: 'alpha', name: '甲', can_start: true, can_export: true, revision: '1'},
    {project_id: 'beta', name: '乙', can_start: false, can_export: false, revision: '2'},
  ],
}
const props = { runId, document: { schema: 'aegis.report_document.v1', sections: [{id:'export', title:'导出'}] } }
let stop: () => void

beforeEach(async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ok:true,json:async () => profile})))
  stop = startAccess()
  await loginAccess('tester', 'test-credential')
  selectProject('alpha')
  await flushPromises()
})

afterEach(() => {
  stop()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('科研产物边界', () => {
  it('高程回执按窗口统计，分片显示来源，缺失邻片时不显示完整覆盖', async () => {
    const version = 'a'.repeat(64)
    const batch = 'register_' + '8'.repeat(32)
    const inputs = ['N29E096', 'N30E096'].map((tile) => ({
      dataset_id: 'research-skadi', batch_id: batch, version, file: tile + '.hgt.gz', sha256: 'c'.repeat(64),
      agent: 'research_agent', step: 'analyze', artifact: 'terrain-supplement.json', artifact_sha256: 'd'.repeat(64),
      steps: [{ name: '合并边界', tool: 'terrain_dem.mosaic' }],
      terrain: { url: tile, tile_cells: 8, tile_void: 0, width: 5, height: 3, valid: 12,
        duplicate_posts: 4, void: 0, uncovered: 3, radius_km: 8, coverage_ratio: 0.8, missing_tiles: ['N30E097'] },
    }))
    vi.spyOn(runs, 'getRunEvidence').mockResolvedValue({ run_id: runId, input_version: version, status: 'verified', outputs: [], inputs })
    const wrapper = mount(RunEvidence, { props: { runId, version, batch } })
    await flushPromises()
    expect(wrapper.get('.terrain').text()).toContain('2 张瓦片')
    expect(wrapper.get('.terrain').text()).toContain('12 个有效点')
    expect(wrapper.get('.terrain').text()).toContain('缺少 N30E097')
    expect(wrapper.text()).not.toContain('完整覆盖')
    expect(wrapper.text()).toContain('terrain_dem.mosaic')
    wrapper.unmount()
  })

  it('差异输入置顶并核对摘录指纹，错页或记录错位不展示', async () => {
    const version = 'a'.repeat(64)
    const batch = 'register_' + '9'.repeat(32)
    const fingerprint = '4'.repeat(64)
    const input = {
      batch_id: batch, version: 'manifest', dataset_id: 'paper', file: 'study.pdf', sha256: 'f'.repeat(64),
      agent: 'research_agent', step: 'literature.retrieve', artifact:'literature.sqlite', artifact_sha256: 'b'.repeat(64), steps: [],
    }
    vi.spyOn(runs,'getRunEvidence').mockResolvedValue({
      run_id: runId, input_version: version, status:'verified', outputs:[], inputs:[
        {...input, page:4, excerpt_sha256:'1'.repeat(64)}, {...input, page:10, excerpt_sha256:fingerprint},
      ],
    })
    const wrapper = mount(RunEvidence, {props:{runId,version,batch,fingerprint,inputIndex:1}})
    await flushPromises()
    expect(wrapper.get('details details').text()).toContain('第 10 页')
    expect(wrapper.findAll('.evidence__selected[open]')).toHaveLength(1)
    for(const inputIndex of [0,4]) {
      await wrapper.setProps({inputIndex})
      await flushPromises()
      expect(wrapper.get('[role="alert"]').text()).toContain('差异输入')
      expect(wrapper.text()).not.toContain('study.pdf')
    }
    wrapper.unmount()
  })

  it('处理深链必须与任务冻结的版本及批次一致，切换后清除旧结果', async () => {
    const version = 'a'.repeat(64)
    const batch = 'register_' + '2'.repeat(32)
    const load = vi.spyOn(runs, 'getRunEvidence').mockResolvedValue({
      run_id: runId, input_version: version, status: 'verified', outputs: [], inputs: [{
        batch_id: batch, version: 'manifest', dataset_id: 'file-a', file: 'archive.csv', sha256: 'f'.repeat(64),
        agent: 'data_agent', step: 'load_real_events', artifact: 'index.sqlite', artifact_sha256: 'b'.repeat(64), steps: [],
      }],
    })
    const wrapper = mount(RunEvidence, { props: { runId, version, batch } })
    await flushPromises()
    expect(wrapper.text()).toContain('archive.csv')
    await wrapper.setProps({ version: 'b'.repeat(64) })
    await flushPromises()
    expect(wrapper.text()).not.toContain('archive.csv')
    expect(wrapper.text()).toContain('无法同时核实')
    await wrapper.setProps({ version, batch: 'register_' + '3'.repeat(32) })
    await flushPromises()
    expect(wrapper.text()).not.toContain('archive.csv')
    expect(load).toHaveBeenCalledTimes(3)
    wrapper.unmount()
  })

  it('无编号或授权不展示导出；以已登记的任务编号获取报告，切换时丢弃旧响应', async () => {
    const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const raw = vi.spyOn(runs,'exportReportDocument')
    let finish!: (file: Awaited<ReturnType<typeof runs.exportHazardRun>>) => void
    const request = vi.spyOn(runs, 'exportHazardRun').mockReturnValue(new Promise(resolve => { finish = resolve }))
    const wrapper = mount(ReportDocument, {props: {document: props.document}})
    expect(wrapper.find('[data-testid="doc-export"]').exists()).toBe(false)
    await wrapper.setProps({runId})
    expect(wrapper.find('[data-testid="doc-print"]').exists()).toBe(false)
    await wrapper.get('[data-testid="doc-export-html"]').trigger('click')
    expect(request).toHaveBeenCalledWith(runId, 'html')
    expect(raw).not.toHaveBeenCalled()
    selectProject('beta')
    finish({format:'html',filename:'report.html',content:'old-project'})
    await flushPromises()
    expect(wrapper.find('[data-testid="doc-export"]').exists()).toBe(false)
    expect(download).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('仅展开时读取输入和产物，隐藏错配的来源，区分无证据与已核验', async () => {
    const read = vi.spyOn(runs,'getRunEvidence')
      .mockResolvedValueOnce({run_id:runId,status:'verified',inputs:[{
        dataset_id:'bomi',version:'2026.12',batch_id:'batch-1',agent:'research_agent',file:'source.csv',
        step:'analyze',sha256:'source-hash',artifact:'index.sqlite',artifact_sha256:'index-hash',
        steps:[{name:'源数据统计',tool:'analyze'}],
      }],outputs:[{agent:'data_agent',sha256:'output-hash'}]})
      .mockResolvedValueOnce({run_id:runId,status:'verified',reason:'旧项目',inputs:[],outputs:[]})
      .mockResolvedValueOnce({run_id:'run_new',status:'unavailable',reason:'旧记录',inputs:[],outputs:[]})
    const wrapper = mount(RunEvidence,{props:{runId}})
    expect(read).not.toHaveBeenCalled()
    const detail = wrapper.get('[data-testid="run-evidence"]')
    ;(detail.element as HTMLDetailsElement).open = true
    await detail.trigger('toggle')
    await flushPromises()
    expect(read).toHaveBeenCalledWith(runId)
    for (const text of ['已核验','2026.12','batch-1','analyze','source-hash','index-hash','output-hash']) {
      expect(wrapper.text()).toContain(text)
    }
    await wrapper.setProps({runId:'run_new'})
    await detail.trigger('toggle')
    await flushPromises()
    expect(wrapper.text()).not.toContain('旧项目')
    expect(wrapper.text()).not.toContain('source-hash')
    await detail.trigger('toggle')
    await flushPromises()
    expect(wrapper.text()).toContain('无可核验记录')
    wrapper.unmount()
  })
})
