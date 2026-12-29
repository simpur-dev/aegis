<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { describeHazardError, findLiteraturePages, type LiteraturePage, type StudySummary } from '@/api/hazards'

const props = defineProps<{ study: StudySummary }>()
const query = ref('')
const hits = ref<LiteraturePage[]>([])
const message = ref('')
const pending = ref(false)
const opened = ref(false)
let active: AbortController | undefined

function clearResults() {
  active?.abort()
  active = undefined
  pending.value = false
  message.value = ''
  hits.value = []
}

watch(() => props.study, () => {
  clearResults()
  opened.value = false
  query.value = ''
})
onBeforeUnmount(clearResults)

async function search() {
  clearResults()
  const version = props.study.version
  const term = query.value.trim()
  if (!version || term.replace(/\s/g, '').length < 2) {
    message.value = '请输入至少两个有效字符'
    return
  }
  const request = new AbortController()
  active = request
  pending.value = true
  try {
    const data = await findLiteraturePages(term, version, request.signal)
    if (request.signal.aborted) return
    if (data.version !== version) {
      message.value = '文献版本已更新，请重新核对资料。'
      return
    }
    hits.value = data.hits
    message.value = data.hits.length ? '找到 ' + data.hits.length + ' 页，已核对摘录优先' : '未找到匹配页，可缩短关键词再试。'
  } catch (error) {
    if (!request.signal.aborted) message.value = describeHazardError(error)
  } finally {
    if (active === request) pending.value = false
  }
}
</script>

<template>
  <section class="literature" data-testid="study-literature" aria-label="文献与方法依据">
    <header>
      <h4>文献与方法依据 <small v-if="study.citations?.length">{{ study.citations.length }} 条</small></h4>
      <button v-if="study.citation_status === 'ready' && study.version" type="button" :aria-expanded="opened"
        @click="opened = !opened; if (!opened) clearResults()">
        {{ opened ? '收起查页' : '查找原文页码' }}
      </button>
    </header>
    <p :class="{ warning: study.citation_status === 'invalid' }">{{ study.citation_note }}</p>
    <div v-if="opened" class="lookup">
      <form role="search" aria-label="文献查页" @submit.prevent="search">
        <input v-model="query" type="search" aria-label="原文关键词" placeholder="在三份文档中查找关键词" maxlength="64" @input="clearResults" />
        <button type="submit" :disabled="pending">{{ pending ? '查找中' : '查找' }}</button>
      </form>
      <p>按字面检索，含目录和 OCR 文字。命中页仅供回查，不会改动报告引用。</p>
      <p role="status">{{ message }}</p>
      <ul v-if="hits.length" tabindex="0" aria-label="匹配页">
        <li v-for="item in hits" :key="item.title + item.page">
          {{ item.title }}<br /><b>{{ item.locator }} · {{ item.matches }} 处</b>
          <small v-if="item.topics.length">已核对摘录 · {{ item.topics.join('、') }}</small>
        </li>
      </ul>
    </div>
    <div class="references">
      <article v-for="ref in study.citations" :key="ref.excerpt_sha256">
        <h5><span>[{{ ref.number }}]</span> {{ ref.topic }}</h5>
        <div>{{ ref.application }}</div>
        <blockquote>“{{ ref.excerpt }}”</blockquote>
        <cite>《{{ ref.title }}》</cite>
        <b>{{ ref.locator }} · {{ ref.section }}</b>
        <details>
          <summary>出版信息与原件校验</summary>
          <p>{{ ref.publication }}</p>
          <a v-if="ref.doi" :href="'https://doi.org/' + ref.doi" target="_blank" rel="noopener noreferrer">DOI {{ ref.doi }} ↗</a>
          <p>{{ ref.extraction }}</p>
          <code>{{ ref.file }}</code>
          <code>原件 SHA-256 {{ ref.sha256 }}</code>
          <code>摘录 SHA-256 {{ ref.excerpt_sha256 }}</code>
        </details>
      </article>
    </div>
  </section>
</template>

<style scoped>
.literature { margin: 18px 0; overflow-wrap: anywhere; }
header, form { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
header { flex-wrap: wrap; }
h4, h5 { font-size: 16px; font-weight: 650; margin: 0; color: inherit; }
h5 { margin-bottom: 4px; }
.references { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(420px, 100%), 1fr)); column-gap: 12px; align-items: start; }
p, small, details, ul { color: var(--aeg-color-text-muted); font-size: 13px; font-weight: 400; }
p { margin: 5px 0; }
.warning { color: var(--aeg-color-status-warning); }
article, .lookup { padding: 14px 16px; margin-top: 10px; border-radius: 13px; font-size: 14px;
  border: 1px solid var(--aeg-color-border-surface); background: linear-gradient(115deg, #30bce412, #527ed909); }
span, b, a { color: var(--aeg-color-status-info); }
li small { color: var(--aeg-color-status-success); }
blockquote { margin: 10px 0; padding: 4px 12px; border-left: 2px solid var(--aeg-color-status-info); line-height: 1.8; }
cite, b, code { display: block; font-style: normal; }
b { font-size: 13px; font-weight: 550; }
code { white-space: normal; font-size: 12px; margin: 5px 0; }
summary { padding: 8px 0 0; cursor: pointer; }
button, input { border: 1px solid var(--aeg-color-border-surface); border-radius: 10px; padding: 7px 12px;
  font-size: 14px; background: var(--aeg-color-sunken); color: inherit; min-height: 38px; }
button { cursor: pointer; background: #379ce81c; }
button:hover { border-color: var(--aeg-color-status-info); }
input { flex: 1; min-width: 0; font-size: 16px; }
ul { max-height: 220px; overflow: auto; list-style: none; margin: 0; padding: 0; }
li { border-top: 1px solid var(--aeg-color-border-surface); padding: 8px 0; }
@media (max-width: 520px) {
  article, .lookup { padding: 12px; }
  button, summary { min-height: 42px; }
}
@media print {
  .lookup, button { display: none; }
  .references { display: block; }
  article { break-inside: avoid; }
}
</style>
