import { onBeforeUnmount, onMounted, ref, shallowRef, watch, type Ref } from 'vue'

import { fetchOverview, type OverviewScopeQuery, type OverviewSection, type OverviewSnapshot } from '@/api/overview'
import { useEventStream } from '@/composables/useEventStream'
import { account, accessRevision } from '@/api/access'

const POLL_MS = 15_000
const EVENT_WINDOW_MS = 500

function retainSection<T>(previous: OverviewSection<T> | undefined, next: OverviewSection<T>): OverviewSection<T> {
  if (previous?.data == null) return next
  if (next.status === 'unavailable') return { ...next, data: previous.data, as_of: previous.as_of }
  if (JSON.stringify(next.data) === JSON.stringify(previous.data)) return { ...next, data: previous.data }
  return next
}

function mergeOverview(previous: OverviewSnapshot | null, next: OverviewSnapshot): OverviewSnapshot {
  return {
    ...next,
    alerts: retainSection(previous?.alerts, next.alerts),
    workflows: retainSection(previous?.workflows, next.workflows),
    risk: retainSection(previous?.risk, next.risk),
    monitor: retainSection(previous?.monitor, next.monitor),
    warnings: retainSection(previous?.warnings, next.warnings),
    map: next.map ? retainSection(previous?.map, next.map) : undefined,
  }
}

export function useOverview(scope: Readonly<Ref<OverviewScopeQuery>>, previousGlobal: OverviewSnapshot | null = null) {
  const snapshot = shallowRef<OverviewSnapshot | null>(null)
  const globalSnapshot = shallowRef<OverviewSnapshot | null>(previousGlobal)
  const refreshing = ref(false)
  const requestFailed = ref(false)
  const online = ref(typeof navigator === 'undefined' || navigator.onLine)
  const { connected, events } = useEventStream()

  let controller: AbortController | undefined
  let poll: ReturnType<typeof setInterval> | undefined
  let queued: ReturnType<typeof setTimeout> | undefined
  let needsRefresh = false
  let mounted = false
  let disposed = false

  const visible = () => document.visibilityState === 'visible'

  async function refresh(): Promise<void> {
    if (!mounted || disposed || !online.value || !visible()) return
    if (controller) {
      needsRefresh = true
      return
    }
    if (queued) {
      clearTimeout(queued)
      queued = undefined
    }
    const attempt = new AbortController()
    const requestScope = scope.value
    const scoped = !!(requestScope.region_code || requestScope.station_id || requestScope.warning_id || requestScope.metric)
    // 选中后只先读取目标。后续轮询同时更新仍在地图上的其它区划，共用取消信号。
    const updateContext = scoped && !!snapshot.value
    controller = attempt
    refreshing.value = true
    try {
      const [next, context] = await Promise.all([
        fetchOverview(attempt.signal, requestScope),
        updateContext ? fetchOverview(attempt.signal, {}, false).catch(() => null) : undefined,
      ])
      if (disposed || attempt.signal.aborted) return
      const previous = snapshot.value
      snapshot.value = mergeOverview(previous, next)
      if (context) globalSnapshot.value = mergeOverview(globalSnapshot.value, {
        ...context, alerts: snapshot.value.alerts, workflows: snapshot.value.workflows, assignments: snapshot.value.assignments,
      })
      if (!scoped) globalSnapshot.value = snapshot.value
      else if (!previous && globalSnapshot.value) {
        snapshot.value.alerts = retainSection(globalSnapshot.value.alerts, next.alerts)
        snapshot.value.workflows = retainSection(globalSnapshot.value.workflows, next.workflows)
      }
      requestFailed.value = context === null
    } catch {
      if (!attempt.signal.aborted && !disposed) requestFailed.value = true
    } finally {
      if (controller === attempt) {
        controller = undefined
        refreshing.value = false
        if (needsRefresh) {
          needsRefresh = false
          schedule()
        }
      }
    }
  }

  function schedule(): void {
    if (queued || disposed || !visible() || !online.value) return
    queued = setTimeout(() => {
      queued = undefined
      void refresh()
    }, EVENT_WINDOW_MS)
  }

  function handleConnectivity(): void {
    online.value = navigator.onLine
    if (online.value) schedule()
  }

  function handleVisibility(): void {
    if (visible()) schedule()
  }

  watch([() => JSON.stringify(scope.value), account, accessRevision], ([, seat, revision], [, oldSeat, oldRevision]) => {
    if (oldSeat !== seat || revision !== oldRevision) globalSnapshot.value = null
    const previous = controller
    controller = undefined
    previous?.abort()
    if (queued) clearTimeout(queued)
    queued = undefined
    needsRefresh = false
    refreshing.value = false
    requestFailed.value = false
    const current = scope.value
    snapshot.value = !current.region_code && !current.station_id && !current.warning_id && !current.metric ? globalSnapshot.value : null
    void refresh()
  }, { flush: 'sync' })

  watch(() => events.value[0], (event) => { if (event) schedule() })
  watch(connected, (now, before) => { if (now && !before && snapshot.value) schedule() })

  onMounted(() => {
    mounted = true
    void refresh()
    poll = setInterval(() => { void refresh() }, POLL_MS)
    document.addEventListener('visibilitychange', handleVisibility)
    window.addEventListener('online', handleConnectivity)
    window.addEventListener('offline', handleConnectivity)
  })

  onBeforeUnmount(() => {
    disposed = true
    controller?.abort()
    if (poll) clearInterval(poll)
    if (queued) clearTimeout(queued)
    document.removeEventListener('visibilitychange', handleVisibility)
    window.removeEventListener('online', handleConnectivity)
    window.removeEventListener('offline', handleConnectivity)
  })

  return { snapshot, globalSnapshot, refreshing, requestFailed, online, refresh }
}
