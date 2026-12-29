<script setup lang="ts">
import { ref } from 'vue'
import {
  accessError, accessProfile, account, checkingAccess, leaveAccess, loginAccess, project, refreshAccess, selectProject,
} from '@/api/access'

const operator = ref('')
const secret = ref<HTMLInputElement>()
const busy = ref(false)

async function submit() {
  if (busy.value || !secret.value?.value.trim()) return
  busy.value = true
  const pending = loginAccess(operator.value, secret.value.value)
  secret.value.value = ''
  try { await pending } finally { busy.value = false }
}
</script>

<template>
  <aside class="access" aria-label="当前身份">
    <span v-if="checkingAccess" role="status">正在核对访问权限…</span>
    <form v-else-if="!account" @submit.prevent="submit" autocomplete="off">
      <strong>个人登录</strong>
      <input v-model.trim="operator" data-testid="access-operator" placeholder="个人编号" aria-label="个人编号" required maxlength="128" />
      <input ref="secret" type="password" autocomplete="off" data-testid="access-key" placeholder="个人令牌" aria-label="个人令牌" required />
      <button type="submit" class="access__primary" :disabled="busy" data-testid="access-login">{{ busy ? '验证中' : '登录' }}</button>
      <small v-if="!accessError">个人令牌仅在本页有效</small>
      <span v-else role="alert">{{ accessError }} <button type="button" @click="refreshAccess()">重试</button></span>
    </form>
    <div v-else class="access__active">
      <strong :title="account">{{ account }}</strong>
      <select aria-label="切换值班或研究项目" data-testid="access-project" :value="project?.project_id ?? ''"
        @change="selectProject(($event.target as HTMLSelectElement).value)">
        <option v-if="accessProfile?.duty_role" value="">值班 · {{ { duty: '值班员', lead: '值班长', admin: '管理员' }[accessProfile.duty_role] }}</option>
        <option v-else value="" disabled>选择研究项目</option>
        <option v-for="item in accessProfile?.projects" :key="item.project_id" :value="item.project_id">科研 · {{ item.name }}</option>
      </select>
      <small v-if="project">{{ project.can_start ? '可发起' : '只读' }} · {{ project.can_export ? '可导出' : '不可导出' }}</small>
      <small v-else-if="accessProfile?.research_unavailable">当前资料仅在科研环境开放</small>
      <button type="button" data-testid="access-refresh" @click="refreshAccess()">核对权限</button>
      <button type="button" data-testid="access-logout" @click="leaveAccess()">退出</button>
      <span v-if="accessError" role="status">{{ accessError }}</span>
    </div>
  </aside>
</template>

<style scoped>
.access {
  position: relative; flex: none; padding: 7px var(--aeg-space-s4);
  color: var(--aeg-color-text); background: var(--aeg-color-overview-panel);
  border-block-end: 1px solid var(--aeg-color-border); font-size: 14px;
}
.access form, .access__active { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.access :is(input, select, button) {
  color: inherit; background: var(--aeg-color-sunken); min-width: 0; min-height: 34px;
  padding: 4px 10px; border: 1px solid var(--aeg-color-border-strong); border-radius: 9px;
}
.access select { max-width: min(380px, 100%); }
.access :is(button, select) { cursor: pointer; }
.access strong { max-width: 12em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.access small { color: var(--aeg-color-text-secondary); font-size: 13px; }
.access .access__primary { background: #2365c8; color: white; }
.access [role="alert"] { color: var(--aeg-risk-text-1); }
@media (max-width: 640px) {
  .access { padding: 6px 10px; }
  .access form, .access__active { gap: 6px; }
  .access input { width: 39%; flex: 1; }
  .access form strong { display: none; }
  .access__active strong { max-width: 5em; }
  .access__active select { flex: 1; }
  .access__active small { order: 2; width: 100%; }
  .access :is(button, select) { padding-inline: 6px; }
}
</style>
