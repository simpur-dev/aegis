<script setup lang="ts">
import { ref, watch } from 'vue'

import { accessRevision } from '@/api/access'
import { activeRecipients, operatorSeat } from '@/api/operatorSeat'

const value = defineModel<string>({ required: true })
defineEmits<{ confirm: [] }>()
const roles = { duty: '值班员', lead: '值班长', admin: '管理员' }
const options = ref<Awaited<ReturnType<typeof activeRecipients>>>([])
const loading = ref(false)
const manual = ref(false)
const unavailable = ref(false)
watch([operatorSeat, accessRevision], async ([seat], _, onCleanup) => {
  value.value = ''
  options.value = []
  unavailable.value = false
  manual.value = false
  loading.value = false
  if (!seat) return
  const ctrl = new AbortController()
  onCleanup(() => ctrl.abort())
  loading.value = true
  try {
    const rows = await activeRecipients(ctrl.signal)
    if (ctrl.signal.aborted) return
    options.value = rows
    manual.value = !rows.length
  } catch {
    if (ctrl.signal.aborted) return
    manual.value = unavailable.value = true
  } finally {
    if (!ctrl.signal.aborted) loading.value = false
  }
}, { immediate: true })
function switchInput() {
  manual.value = !manual.value
  value.value = ''
}
</script>

<template>
  <div class="recipient">
    <span v-if="unavailable" role="status">席位列表暂不可用，可输入已知编号。</span>
    <div class="recipient-row">
      <input v-if="manual" v-model.trim="value" aria-label="受理席位编号" placeholder="受理席位编号" maxlength="32"
        autocomplete="off" @keyup.enter="value && $emit('confirm')" />
      <select v-else v-model="value" :disabled="loading" aria-label="选择受理席位">
        <option disabled value="">{{ loading ? '正在读取席位…' : '选择受理席位' }}</option>
        <option v-for="op in options" :key="op.id" :value="op.id">
          {{ op.name }}{{ op.name === op.id ? '' : ' · ' + op.id }}{{ op.role ? ' · ' + roles[op.role] : '' }}{{ op.id === operatorSeat ? '（当前）' : '' }}
        </option>
      </select>
      <button v-if="options.length" type="button" @click="switchInput">{{ manual ? '选席位' : '输编号' }}</button>
    </div>
  </div>
</template>

<style scoped>
.recipient { flex: 1 1 210px; min-width: 0; font-size: 13px; }
.recipient-row { display: flex; align-items: center; gap: 8px; }
.recipient-row :is(input, select) {
  flex: 1; width: 100%; min-width: 0; min-height: 40px; border-radius: 9px;
  border: 1px solid var(--aeg-color-border-strong); background: var(--aeg-color-card);
  color: var(--aeg-color-text); padding: 5px 8px; font-size: 14px;
}
button { flex: none; cursor: pointer; min-height: 40px; color: var(--aeg-color-overview-accent); border: none; background: transparent; }
</style>
