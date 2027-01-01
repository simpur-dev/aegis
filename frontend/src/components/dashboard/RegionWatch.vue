<script setup lang="ts">
import { RadarChartOutlined, CloudOutlined, RightOutlined, SearchOutlined } from '@ant-design/icons-vue'
import { computed, nextTick, ref, watch } from 'vue'

import type { OverviewSelection, OverviewSnapshot, RegionDirectory } from '@/api/overview'
import { RISK_LABELS } from '@/api/types'
import { formatOperatingTime } from '@/utils/clock'
import { attentionList } from './dutyAssessment'

const props = defineProps<{
  snapshot?: OverviewSnapshot | null
  directory?: RegionDirectory
  names: Map<string, string>
  failed: boolean
  paused: boolean
  current: OverviewSelection
}>()
const emit = defineEmits<{ select: [NonNullable<OverviewSelection>]; retry: [] }>()
const query = ref('')
const open = ref(false)
const active = ref(0)
const submitted = ref('')
function confirm() {
  if (choices.value[active.value]) choose(choices.value[active.value])
  else if (!props.directory && !props.failed) submitted.value = query.value.trim()
}
watch(() => props.directory, directory => {
  if (directory && open.value && submitted.value && submitted.value === query.value.trim() && choices.value.length === 1) {
    choose(choices.value[0])
  }
  submitted.value = ''
})
async function showOptions() {
  open.value = true
  await nextTick()
  if (window.matchMedia?.('(max-width: 899px)').matches) {
    root.value?.closest('section')?.scrollIntoView?.({ block: 'start' })
  }
}
const root = ref<HTMLElement>()
const attention = computed(() => attentionList(props.snapshot).slice(0, 3))
const codes = computed(() => {
  const list = new Set(props.names.keys())
  for (const station of props.snapshot?.monitor.data?.stations ?? []) if (station.region_code) list.add(station.region_code)
  for (const warning of props.snapshot?.warnings.data?.items ?? []) {
    if (warning.source_scope === 'field') warning.region_codes.forEach(code => list.add(code))
  }
  return [...list]
})
const choices = computed(() => {
  const term = query.value.trim()
  if (!term) return [...codes.value].sort((a, b) => Number(!!county(b)?.archive) - Number(!!county(a)?.archive))
  return codes.value.filter(code => [code, props.names.get(code), county(code)?.prefecture].some(s => s?.includes(term)))
})
const counties = computed(() => new Map(props.directory?.counties.map(row => [row.code, row])))
const county = (code: string) => counties.value.get(code)
const archives = computed(() => props.directory?.counties.filter(c => c.archive) || [])
watch(query, () => { active.value = 0; submitted.value = ''; if (query.value) open.value = true })
function choose(code?: string) {
  if (!code) return
  root.value?.querySelector('input')?.blur()
  query.value = ''
  open.value = false
  emit('select', { kind: 'region', regionCode: code })
}
function step(delta: number) {
  if (!open.value) { open.value = true; active.value = 0; return }
  const count = choices.value.length
  if (!count) return
  active.value = (active.value + delta + count) % count
  root.value?.querySelectorAll('[role=option]').item(active.value)?.scrollIntoView?.({ block: 'nearest' })
}
function onBlur(event: FocusEvent) {
  if (!root.value?.contains(event.relatedTarget as Node)) { open.value = false; submitted.value = '' }
}
</script>

<template>
  <section class="watch" aria-label="区域研判" tabindex="-1">
    <header>
      <h2><RadarChartOutlined aria-hidden="true" />区域研判</h2>
      <small v-if="paused" role="status">更新暂停</small>
      <small v-else-if="current">已选 · {{ names.get(current.regionCode) || current.regionCode || '未分区' }}</small>
      <small v-else-if="attention.length">现场优先关注 · 按等级</small>
      <small v-else-if="directory">{{ directory.counties.length }} 个县区可查</small>
    </header>
    <div ref="root" class="picker" @focusout="onBlur" @keydown.esc.stop="open = false">
      <SearchOutlined aria-hidden="true" />
      <input type="search" v-model="query" aria-label="查询区域" placeholder="输入县区名称或区划代码"
        role="combobox" autocomplete="off" aria-autocomplete="list" :aria-expanded="open"
        aria-controls="area-options" :aria-activedescendant="open && choices[active] ? 'area-' + choices[active] : undefined"
        @focus="showOptions" @click="showOptions" @keydown.down.prevent="step(1)" @keydown.up.prevent="step(-1)"
        @keydown.enter.prevent="!$event.isComposing && confirm()" />
      <div v-show="open" class="options" role="listbox" aria-label="区划检索结果" id="area-options">
        <button v-for="(code, i) in choices" :key="code" :id="'area-' + code" type="button"
          role="option" :aria-selected="active === i" tabindex="-1" @mousedown.prevent @click="choose(code)">
          <strong>{{ names.get(code) || code }}</strong>
          <small>{{ county(code)?.archive ? '含历史降水 · ' : '' }}{{ county(code)?.prefecture }} {{ names.has(code) ? code : '' }}</small>
        </button>
        <p v-if="!choices.length">{{ failed ? '区划目录暂不可用' : directory ? '未找到匹配区划' : '正在加载区划…' }}</p>
      </div>
    </div>
    <p v-if="failed" class="notice" role="status">区划目录暂不可用 <button @click="emit('retry')">重试</button></p>
    <ul v-if="!current && attention.length" aria-label="现场优先关注区域">
      <li v-for="item in attention" :key="item.target.regionCode">
        <button type="button" @click="emit('select', item.target)">
          <b :style="{ color: 'var(--aeg-risk-text-' + item.level + ')' }">{{ RISK_LABELS[item.level] }}</b>
          <span><strong>{{ names.get(item.target.regionCode) || item.target.regionCode }}</strong>
            <small>{{ item.reason }} · {{ formatOperatingTime(item.at).slice(0,16) }}</small></span>
          <RightOutlined aria-hidden="true" />
        </button>
      </li>
    </ul>
    <div class="archives" v-else-if="!current && archives.length">
      <small><CloudOutlined aria-hidden="true" /> 历史降水</small>
      <button v-for="row in archives" :key="row.code" type="button" @click="choose(row.code)">{{ row.name }}</button>
    </div>
  </section>
</template>

<style scoped>
.watch { grid-area: watch; padding: 14px 16px 12px; position: relative; }
header, h2, .picker, .archives, button { display: flex; align-items: center; gap: 8px; }
header { justify-content: space-between; margin-bottom: 10px; }
h2 { margin: 0; font-size: 17px; font-weight: 650; }
h2 .anticon { color: var(--overview-accent); filter: drop-shadow(0 0 5px var(--overview-gleam)); }
small, p { color: var(--overview-muted); font-size: 13px; margin: 0; }
button, input { color: inherit; font: inherit; font-size: 14px; border: none; background: none; }
button { cursor: pointer; }
.picker { position: relative; }
.picker > .anticon { position: absolute; left: 13px; color: var(--overview-accent); font-size: 16px; pointer-events: none; }
input { min-width: 0; width: 100%; height: 44px; padding: 0 12px 0 38px; border-radius: 10px; border: 1px solid var(--overview-border); background: var(--overview-subtle); }
input::placeholder { color: var(--overview-muted); }
input:focus, button:focus-visible { outline: 2px solid var(--overview-accent); outline-offset: 1px; }
.options { position: absolute; inset: calc(100% + 6px) 0 auto; z-index: 15; max-height: min(240px, 33dvh); overflow: auto;
  background: var(--overview-face); border: 1px solid var(--overview-gleam); box-shadow: var(--overview-shadow); border-radius: 12px; padding: 5px; }
.options p { padding: 12px; }
.options button, li button { width: 100%; min-height: 44px; justify-content: space-between; border-radius: 7px; padding: 6px 9px; }
button:is(:hover,[aria-selected=true]) { background: var(--overview-hover); color: var(--overview-accent); }
ul { list-style: none; margin: 6px 0 0; padding: 0; }
li + li { border-top: 1px solid var(--overview-border); }
li button { padding: 8px 0; gap: 12px; }
li button > span:first-of-type { display: grid; text-align: left; margin-right: auto; gap: 3px; }
li small { font-size: 12px; }
li b { font-size: 13px; padding: 4px 6px; border: 1px solid currentColor; border-radius: 6px; flex: none; }
.archives { flex-wrap: wrap; margin-top: 8px; gap: 4px 7px; }
.archives small { margin-right: auto; }
.archives button, .notice button { padding: 0 9px; min-height: 38px; color: var(--overview-accent); font-size: 13px; font-weight: 550;
  background: var(--overview-wash); border: 1px solid var(--overview-border); border-radius: 8px; }
.archives button:hover { border-color: currentColor; }
@media (max-width: 899px) {
  .watch { padding: 9px 11px; }
  header { margin-bottom: 6px; }
  h2 { font-size: 15px; }
  input { font-size: 16px; }
  .archives { display: none; }
  .watch { display: grid; grid-template-columns: auto minmax(0,1fr); align-items: center; gap: 0 12px; padding-block: 7px; }
  header { display: grid; gap: 2px; margin: 0; }
  h2 { gap: 4px; }
  header small { font-size: 12px; max-width: 100px; overflow-wrap: anywhere; }
  .picker { position: static; }
  .picker > .anticon { position: relative; left: 27px; margin-left: -22px; }
  input { padding-left: 30px; padding-right: 3px; }
  input::placeholder { font-size: 13px; }
  .options { inset-inline: 4px; }
  .watch { scroll-margin-top: 8px; }
  .watch:has(input[aria-expanded=true]) .options { position: static; grid-column: 1/-1; margin-top: 6px; max-height: min(235px, 38dvh); box-shadow: none; }
  .watch:has(input[aria-expanded=true]) .picker { display: contents; }
  .watch:has(input[aria-expanded=true]) .picker > .anticon { display: none; }
  .watch:has(input[aria-expanded=true]) input { padding-left: 8px; }
  .watch ul, .notice { grid-column: 1 / -1; }
}
@media (max-width: 370px), (min-width: 900px) and (max-width: 1040px) {
  .archives { gap: 4px; }
  input::placeholder { font-size: 12px; }
  .archives button { padding: 0 5px; }
  .archives .anticon { display: none; }
}
@media (max-width: 370px) and (max-height: 700px) {
  .watch { padding-block: 4px; }
}
</style>
