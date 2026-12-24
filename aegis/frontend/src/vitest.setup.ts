/**
 * vitest 运行前置（**测试环境修正，不改动任何断言**）。
 *
 * 【为什么需要】
 * Node 25 自带实验性全局 Web Storage。在没有给 `--localstorage-file` 有效路径时，它注入的
 * `localStorage` 是个**空对象**——没有 `clear` / `getItem` / `setItem`，并且会连带把
 * jsdom 的 `window.localStorage` 也变成空对象。
 * 结果是一批用例在 `beforeEach` 里就炸（`localStorage.clear is not a function`），
 * 与被测代码无关，却会把后续真实回归淹没（实测 31 项）。
 *
 * 【怎么修】
 * 仅当全局与 window 的 localStorage **都残缺**时，装一个符合 Storage 接口的内存实现。
 * 用例若要模拟"存储不可用"，仍可自行覆盖该全局对象——这里不屏蔽任何错误。
 */
function createMemoryStorage(): Storage {
  const map = new Map<string, string>()
  return {
    get length(): number {
      return map.size
    },
    key(index: number): string | null {
      return Array.from(map.keys())[index] ?? null
    },
    getItem(key: string): string | null {
      return map.has(key) ? (map.get(key) as string) : null
    },
    setItem(key: string, value: string): void {
      map.set(key, String(value))
    },
    removeItem(key: string): void {
      map.delete(key)
    },
    clear(): void {
      map.clear()
    },
  } as Storage
}

function isBroken(candidate: unknown): boolean {
  return !candidate || typeof (candidate as { clear?: unknown }).clear !== 'function'
}

const globalStorage = (globalThis as { localStorage?: unknown }).localStorage
const windowStorage = typeof window !== 'undefined' ? (window as { localStorage?: unknown }).localStorage : undefined

if (isBroken(globalStorage) && isBroken(windowStorage)) {
  const storage = createMemoryStorage()
  for (const target of [globalThis, typeof window !== 'undefined' ? window : null]) {
    if (!target) continue
    try {
      Object.defineProperty(target, 'localStorage', {
        value: storage,
        configurable: true,
        writable: true,
      })
    } catch {
      // 目标不可配置时跳过：宁可保留现状，也不在 setup 里抛错掩盖真实失败
    }
  }
}
