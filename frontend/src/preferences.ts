import { shallowRef, watch } from 'vue'
import { useWorkspace } from './workspace'

// Each choice has its own key, so two open tabs can update unrelated views independently.
export function preferences(userId: number | undefined, groupId?: number) {
  const prefix = `purrai:preferences:v1:${userId}:${groupId ?? 'account'}:`
  function read(name: string) {
    if (!Number.isSafeInteger(userId)) return null
    try { return localStorage.getItem(prefix + name) } catch { return null }
  }
  function save(name: string, value: string) {
    if (!Number.isSafeInteger(userId)) return
    try { localStorage.setItem(prefix + name, value) } catch { /* Storage can be disabled or full. */ }
  }
  function choice<T extends string>(name: string, options: readonly T[], fallback: T): T {
    const value = read(name)
    return options.find(option => option === value) ?? fallback
  }
  function tab<T extends string>(name: string, options: readonly T[], fallback: T) {
    const selected = shallowRef(choice(name, options, fallback))
    watch(selected, value => { if (options.includes(value)) save(name, value) }, { flush: 'sync' })
    return selected
  }
  function group() {
    const id = Number(read('group'))
    return Number.isSafeInteger(id) && id < 0 ? id : null
  }
  function disclosure(name: string) {
    return {
      open: read(name) === 'true',
      onToggle(event: Event) { save(name, String((event.currentTarget as HTMLDetailsElement).open)) },
    }
  }
  return { choice, tab, group, save, disclosure }
}

export function usePreferences(groupId?: number) {
  return preferences(useWorkspace().me.value?.id, groupId)
}
