<script setup lang="ts">
import {
  Alert as AAlert,
  Button as AButton,
  Card as ACard,
  Divider as ADivider,
  Empty as AEmpty,
  List as AList,
  ListItem as AListItem,
  Space as ASpace,
  Tag as ATag,
} from 'ant-design-vue'
/**
 * MapStatusPanel —— 「一张图」左列：离线状态 + 未定位清单 + 未渲染的几何。
 *
 * 从原 `MapPanel.vue` 拆出来的左半（2026-10-30）。仍然只有 props/emits：
 * 不取数、不判断、不认识 Cesium；分组规则在 entities.ts。
 */

import { computed } from 'vue'
import { LeftOutlined, ReloadOutlined } from '@ant-design/icons-vue'

import type { RejectedGeometry, UnlocatedItem, UnlocatedReason } from '@/components/map/entities'
import { groupUnlocatedByReason, UNLOCATED_LABELS } from '@/components/map/entities'
import type { NetworkStatus } from '@/components/map/offline'
import { NETWORK_LABELS, NETWORK_TAG_COLORS } from '@/components/map/offline'

const props = defineProps<{
  status: NetworkStatus
  plotted?: number
  display?: boolean
  collapsible?: boolean
  statusReason: string
  basemapMessage: string
  terrainMessage: string
  unlocated: UnlocatedItem[]
  rejected: RejectedGeometry[]
  zoom: number
  loading: boolean
  /** 三维场景起不来的原因（null 表示正常）；此时面板仍然可用。 */
  sceneError: string | null
}>()

const emit = defineEmits<{
  (event: 'select', featureId: string): void
  (event: 'refresh'): void
  (event: 'collapse'): void
}>()

// 分组规则本身在 entities.ts（本组件不判断），这里只是把那份结果摆出来
const unlocatedGroups = computed(() => groupUnlocatedByReason(props.unlocated))
const shortReason: Record<UnlocatedReason, string> = {
  'station-without-coord': '站点缺少坐标',
  'region-without-anchor': '区域缺少锚点',
  'no-anchor': '要素缺少位置',
}
</script>

<template>
  <a-card v-if="props.display" size="small" title="数据状态" class="display-status">
    <template #extra>
      <a-button type="text" size="small" :loading="props.loading" @click="emit('refresh')">
        <template #icon><ReloadOutlined /></template>刷新
      </a-button>
      <a-button v-if="props.collapsible" type="text" size="small" aria-label="收起数据状态" @click="emit('collapse')"><LeftOutlined /></a-button>
    </template>
    <div class="display-status__totals">
      <div>业务上图<strong>{{ props.plotted ?? 0 }}</strong></div>
      <div class="display-status__pending">未定位<strong>{{ props.unlocated.length }}</strong></div>
    </div>
    <a-tag :color="NETWORK_TAG_COLORS[props.status]" :title="props.statusReason">
      {{ NETWORK_LABELS[props.status] }} · 缩放 {{ props.zoom }}
    </a-tag>
    <dl class="display-status__sources">
      <div><dt>底图</dt><dd>{{ props.basemapMessage }}</dd></div>
      <div><dt>地形</dt><dd>{{ props.terrainMessage }}</dd></div>
    </dl>
    <details class="display-status__section" open>
      <summary>未定位清单</summary>
      <p v-if="!unlocatedGroups.length" class="note">暂无未定位要素</p>
      <details v-for="group in unlocatedGroups" :key="group.reason" class="display-status__group">
        <summary :title="group.label">{{ shortReason[group.reason] }} <b>{{ group.count }}</b></summary>
        <div class="display-status__items">
          <button v-for="item in props.unlocated.filter((item) => item.reason === group.reason)" :key="item.id"
            type="button" @click="emit('select', item.id)">{{ item.title }}</button>
        </div>
      </details>
    </details>
    <details v-if="props.rejected.length || props.sceneError || $slots.diagnostics" class="display-status__section">
      <summary>诊断详情<span v-if="props.rejected.length">（{{ props.rejected.length }} 条）</span></summary>
      <p class="note">{{ props.statusReason }}</p>
      <p v-if="props.sceneError" class="note">{{ props.sceneError }}</p>
      <p v-for="item in props.rejected" :key="item.index" class="note">{{ item.id }} · {{ item.detail }}</p>
      <slot name="diagnostics" />
    </details>
  </a-card>
  <div v-else class="panel">
    <a-card size="small" title="离线状态">
      <template #extra>
        <a-button size="small" :loading="props.loading" @click="emit('refresh')">刷新</a-button>
      </template>
      <a-space direction="vertical" size="small" style="width: 100%">
        <a-tag :color="NETWORK_TAG_COLORS[props.status]">
          {{ NETWORK_LABELS[props.status] }} · 缩放 {{ props.zoom }}
        </a-tag>
        <div class="note">{{ props.statusReason }}</div>
        <a-divider style="margin: 4px 0" />
        <div class="note">底图：{{ props.basemapMessage }}</div>
        <div class="note">地形：{{ props.terrainMessage }}</div>
        <a-alert
          v-if="props.sceneError"
          type="error"
          show-icon
          message="三维场景不可用"
          :description="props.sceneError"
        />
      </a-space>
    </a-card>

    <a-card size="small">
      <template #title>
        未定位清单
        <a-tag v-if="props.unlocated.length" color="orange">{{ props.unlocated.length }}</a-tag>
      </template>
      <a-empty v-if="!props.unlocated.length" description="全部要素均已落到图上" />
      <!-- 光给一个总数答不了"我到底缺哪几样"：站点缺坐标与区域没烘焙锚点
           是两件要找不同的人办的事，混在一个数字里就都看不见了 -->
      <div v-if="unlocatedGroups.length" class="unlocated-groups" data-testid="unlocated-groups">
        <span v-for="group in unlocatedGroups" :key="group.reason" class="unlocated-group">
          {{ group.label }} × {{ group.count }}
        </span>
      </div>
      <!-- 上面那句"全部要素均已落到图上"已经说完了，这里再挂一个空列表就会叠出第二句
           antd 默认的"暂无数据"（真机 @1440 空数据档量到：同一块卡里两句并存，互相打脸）。
           所以列表只在真有内容时渲染。 -->
      <a-list v-else-if="props.unlocated.length > 0" size="small" :data-source="props.unlocated">
        <template #renderItem="{ item }">
          <a-list-item>
            <a-space direction="vertical" :size="0" style="width: 100%">
              <span class="unlocated-title">{{ item.title }}</span>
              <span class="note">{{ UNLOCATED_LABELS[item.reason as UnlocatedReason] }}</span>
            </a-space>
            <template #actions>
              <a-button type="link" size="small" @click="emit('select', item.id)">详情</a-button>
            </template>
          </a-list-item>
        </template>
      </a-list>
      <div class="note tip">
        宁可列清单，也不把无坐标要素画到 (0,0)：一个位于几内亚湾的假站点会被误读成"高原没灾情"。
      </div>
    </a-card>

    <a-card v-if="props.rejected.length" size="small" title="未上图的要素">
      <!-- 原始拒绝原因是诊断信息：默认收进折叠，值班员第一眼不该读引擎内部串 -->
      <details class="rejected-diag">
        <summary>诊断详情（{{ props.rejected.length }} 条）</summary>
        <a-list size="small" :data-source="props.rejected">
          <template #renderItem="{ item }">
            <a-list-item>
              <span class="note">#{{ item.index }} {{ item.id }} — {{ item.reason }}（{{ item.detail }}）</span>
            </a-list-item>
          </template>
        </a-list>
      </details>
    </a-card>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.note {
  font-size: 12px;
  color: var(--aeg-color-text-secondary);
  line-height: 1.6;
}
.tip {
  margin-top: 8px;
}
.unlocated-groups {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--aeg-color-text-secondary);
}
.unlocated-group {
  border-left: 2px solid var(--aeg-color-status-warning);
  padding-left: 6px;
}
.unlocated-title {
  font-size: 13px;
}
.display-status :deep(.ant-card-extra) { display: flex; gap: 3px; }
.display-status :deep(.ant-card-extra .ant-btn) { color: inherit; }
.display-status__totals {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  margin: 2px 0 18px;
  font-size: 13px;
}
.display-status__totals > div + div {
  border-inline-start: 1px solid var(--map-panel-line);
  padding-inline-start: 16px;
}
.display-status__totals strong {
  display: block;
  font-variant-numeric: tabular-nums;
  font-size: 28px;
  line-height: 1.2;
  margin-top: 5px;
}
.display-status__pending { color: var(--aeg-tag-orange-text); }
.display-status__sources { margin: 14px 0; }
.display-status__sources > div {
  display: grid;
  grid-template-columns: 36px 1fr;
  gap: 8px;
  border-top: 1px solid var(--map-panel-line);
  padding: 6px 0;
}
.display-status__sources dd { margin: 0; }
.display-status__section { border-top: 1px solid var(--map-panel-line); padding-block: 10px 4px; }
.display-status__section > summary { font-weight: 650; }
.display-status__section summary { cursor: pointer; }
.display-status__group { border-bottom: 1px solid var(--map-panel-line); }
.display-status__group summary {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-block: 8px;
  padding-inline-start: 6px;
  font-size: 13px;
}
.display-status__group summary::-webkit-details-marker { display: none; }
.display-status__group summary::before {
  content: '';
  width: 2px;
  height: 16px;
  background: var(--aeg-color-status-warning);
  border-radius: 2px;
}
.display-status__group b { margin-inline-start: auto; font-variant-numeric: tabular-nums; }
.display-status__group summary::after { content: '›'; font-size: 16px; }
.display-status__group[open] summary::after { transform: rotate(90deg); }
.display-status__items {
  display: grid;
  max-height: 128px;
  overflow-y: auto;
  overscroll-behavior: contain;
}
.display-status__items button {
  border: 0;
  background: transparent;
  color: inherit;
  text-align: start;
  padding: 5px 12px;
  cursor: pointer;
}
.display-status__items button:hover { background: var(--aeg-color-brand-soft); }
</style>
