<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { api, time } from './api'
import { applyBeijingDates, type DateRange } from './query'
import { useLatestRequest } from './composables/useLatestRequest'
import { useRefresh } from './composables/useRefresh'
import type { ArchivedDetail, ArchivedMessage, ArchivePage, ArchiveRecording } from './types'
import ArchiveStorageDialog from './components/ArchiveStorageDialog.vue'
import DateRangeFilter from './components/DateRangeFilter.vue'
import ArchiveRulePreviewDialog from './components/ArchiveRulePreviewDialog.vue'
import { route, savedFilters, saveFilters } from './navigation'
import { usePreferences } from './preferences'
import { operationError } from './presentation'

const props = defineProps<{ groupId: number; refreshKey: number }>()
const local = usePreferences(props.groupId)
const recording = ref<ArchiveRecording>({ state: 'unknown', reason: '' })
const recordingLabels: Record<string, string> = { active: '正在记录新消息', disabled: '已停止记录新消息', capacity_paused: '容量不足，已暂停记录' }
const recordingLabel = computed(() => recordingLabels[recording.value.state] || '归档状态待确认')
const listing = useLatestRequest(), details = useLatestRequest()
const { busy } = listing, { busy: detailBusy } = details
const error = computed(() => listing.error.value || details.error.value)
const rows = ref<ArchivedMessage[]>([]), total = ref(0), page = ref(1)
const opened = ref(false), detail = ref<ArchivedDetail | null>(null)
const storageOpen = ref(false)
const sampleOpen = ref(false), sampleIds = ref<string[]>([])
const filters = reactive({ query: '', sender_id: '', message_type: '', flagged: false, deletion: '', dates: null as DateRange })
const applied = ref(''), requested = ref('')
const hasResult = ref(false), retained = ref(false)
let acceptedPage = 1
let written = route.value.params.get('filter') || ''
function restoreQuery() {
  const saved = savedFilters('messages')
  requested.value = typeof saved.query === 'string' ? saved.query : ''
  page.value = Number.isInteger(saved.page) && saved.page > 0 ? saved.page : 1
  const query = new URLSearchParams(requested.value)
  if (!route.value.params.has('filter')) {
    const type = local.choice('messages.type', Object.keys(types), '')
    const deletion = local.choice('messages.deletion', Object.keys(states), '')
    if (type) query.set('message_type', type)
    if (deletion) query.set('deletion', deletion)
    if (local.choice('messages.flagged', ['true'], '') === 'true') query.set('flagged', 'true')
    requested.value = query.toString()
  }
  for (const key of ['query', 'sender_id', 'message_type', 'deletion'] as const) filters[key] = query.get(key) || ''
  filters.flagged = query.get('flagged') === 'true'
  const dateText = (value: string) => new Date(Number(value) * 1000 + 8 * 3600000).toISOString().slice(0, 19).replace('T', ' ')
  const after = query.get('after'), before = query.get('before')
  try { filters.dates = after && before ? [dateText(after), dateText(before)] : null } catch { filters.dates = null }
}
const states: Record<string, string> = { not_requested: '未发起删除', pending: '等待删除', failed: '删除失败', deleted: 'PurrAI 已确认删除', already_absent: '删除时已不存在' }
const types: Record<string, string> = { text: '文字', checklist: '核对清单', rich_message: '富文本', game: '游戏', invoice: '账单', photo: '图片', video: '视频', document: '文件', animation: '动图', sticker: '贴纸', voice: '语音', audio: '音频', video_note: '视频留言', contact: '联系人', location: '位置', venue: '地点', poll: '投票', service: '群事件', unknown: '历史摘录' }
restoreQuery()
const exportUrl = computed(() => `/api/groups/${props.groupId}/messages/export?${applied.value}`)
async function load(apply = false, change = false) {
  details.error.value = ''
  retained.value = hasResult.value
  await listing.run(async () => {
    let candidate = requested.value
    if (apply) {
      if (filters.sender_id && !/^-?\d+$/.test(filters.sender_id.trim())) throw new Error('请填写有效的用户或频道数字 ID')
      const query = new URLSearchParams()
      for (const key of ['query', 'sender_id', 'message_type', 'deletion'] as const) if (filters[key]?.trim()) query.set(key, filters[key].trim())
      if (filters.flagged) query.set('flagged', 'true')
      applyBeijingDates(query, filters.dates)
      candidate = query.toString()
    }
    requested.value = candidate
    const number = apply ? 1 : page.value
    const result = await api<ArchivePage>(`/api/groups/${props.groupId}/messages?${candidate}&page_number=${number}`)
    return { result, query: candidate, number }
  }, ({ result, query, number }) => {
    rows.value = result.items; total.value = result.total
    applied.value = query; page.value = acceptedPage = number
    if (apply) {
      const params = new URLSearchParams(query)
      local.save('messages.type', params.get('message_type') || '')
      local.save('messages.deletion', params.get('deletion') || '')
      local.save('messages.flagged', params.get('flagged') || '')
    }
    hasResult.value = true; retained.value = false; sampleIds.value = []
    const saved = {section: 'messages', query, page: number}
    written = JSON.stringify(saved); saveFilters(saved, !(apply || change))
    recording.value = result.recording || { state: 'unknown', reason: '' }
  }, () => { if (hasResult.value) { page.value = acceptedPage; requested.value = applied.value } })
}
async function show(row: ArchivedMessage) {
  detail.value = null; opened.value = true; listing.error.value = ''
  await details.run(() => api<ArchivedDetail>(`/api/groups/${props.groupId}/messages/${row.id}`), result => { detail.value = result })
}
watch(opened, value => { if (!value) { details.cancel(); detail.value = null } }, { flush: 'sync' })
watch(() => route.value.params.get('filter') || '', value => {
  if (value !== written) { written = value; restoreQuery(); void load(false) }
})
watch(() => props.groupId, () => { opened.value = false; void load(true) })
useRefresh(() => load(false), () => props.refreshKey)
</script>

<template>
  <section class="panel archive-panel" v-loading="busy">
    <div class="panel-title"><el-tag :type="recording.state === 'active' ? 'success' : recording.state === 'capacity_paused' ? 'warning' : 'info'">{{ recordingLabel }}</el-tag><el-button @click="storageOpen = true">容量与整理</el-button></div>
    <el-alert v-if="recording.reason" :title="recording.reason" type="warning" :closable="false"/>
    <form class="filterbar" aria-label="筛选归档消息" @submit.prevent="load(true)">
      <el-input v-model="filters.query" aria-label="归档关键词" placeholder="搜索正文、昵称或历史编辑" clearable/>
      <el-input v-model="filters.sender_id" aria-label="归档发送者 ID" placeholder="用户或频道数字 ID" clearable/>
      <el-button type="primary" native-type="submit">查询归档</el-button>
      <details class="advanced-filters" :open="Boolean(filters.message_type || filters.deletion || filters.flagged || filters.dates?.some(value => value))">
      <summary>更多筛选{{ filters.message_type || filters.deletion || filters.flagged || filters.dates?.some(value => value) ? ' · 已设置' : '' }}</summary>
      <div class="filter-options">
      <el-select v-model="filters.message_type" aria-label="归档消息类型" placeholder="全部消息类型" clearable><el-option v-for="(name, key) in types" :key="key" :value="key" :label="name"/></el-select>
      <el-select v-model="filters.deletion" aria-label="归档删除状态" placeholder="全部删除状态" clearable><el-option v-for="(name, key) in states" :key="key" :value="key" :label="name"/></el-select>
      <DateRangeFilter v-model="filters.dates"/>
      <el-checkbox v-model="filters.flagged">只看命中规则</el-checkbox>
      </div>
      </details>
      <a class="archive-download" :href="hasResult && !busy ? exportUrl : undefined" :aria-disabled="!hasResult || busy">导出当前查询 JSONL</a>
    </form>
    <el-alert v-if="error" :title="error" type="error" :closable="false"/>
    <p v-if="listing.error.value && retained" class="muted" role="status">查询失败，仍显示上次成功查询的结果；导出也使用上次成功的条件。</p>
    <el-button v-if="sampleIds.length" @click="sampleOpen = true">试跑所选 {{ sampleIds.length }} 条归档</el-button>
    <el-table :data="rows" row-key="id" empty-text="暂无匹配的归档消息" @selection-change="sampleIds = $event.map((row: ArchivedMessage) => row.id)">
      <el-table-column type="selection" width="45"/>
      <el-table-column label="发送时间" min-width="175"><template #default="{ row }">{{ time(row.sent_at) }}<div v-if="row.source === 'violation_excerpt'" class="cell-sub">历史摘录</div></template></el-table-column>
      <el-table-column label="发送者" min-width="170"><template #default="{ row }">{{ row.sender_name || '未知' }}<div v-if="row.username || row.sender_type === 'chat'" class="cell-sub"><span v-if="row.username">@{{ row.username }}</span> {{ row.sender_type === 'chat' ? '频道身份' : '' }}</div></template></el-table-column>
      <el-table-column label="内容" min-width="250"><template #default="{ row }"><span class="archive-excerpt">{{ row.text || row.caption || `（${types[row.message_type] || row.message_type}）` }}</span></template></el-table-column>
      <el-table-column label="命中原因" min-width="180"><template #default="{ row }">{{ row.violation?.reasons.join('；') || '未命中规则' }}</template></el-table-column>
      <el-table-column label="删除结果" min-width="170"><template #default="{ row }">{{ states[row.deletion_state] }}<div class="cell-sub">{{ operationError(row.deletion_error) }}</div></template></el-table-column>
      <el-table-column label="操作" width="95" fixed="right"><template #default="{ row }"><el-button text @click="show(row)">查看详情</el-button></template></el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :page-size="20" :total="total" layout="prev, pager, next, total" @current-change="load(false, true)"/>
  </section>
  <el-drawer v-model="opened" title="归档消息详情" size="min(760px, 96vw)">
    <div v-loading="detailBusy" class="archive-detail">
      <el-alert v-if="error" :title="error" type="error" :closable="false"/>
      <template v-if="detail">
        <p>消息 {{ detail.origin_message_id || detail.message_id }} · {{ detail.sender_name }} <span v-if="detail.username">@{{ detail.username }}</span>（{{ detail.sender_id }}）</p>
        <el-alert v-if="detail.origin_group_id" :title="`原普通群 ${detail.origin_group_id} 的历史消息，保留原始编号与内容，不用于新超级群的消息操作。`" type="info" :closable="false"/>
        <p>{{ states[detail.deletion_state] }} {{ detail.deletion_error }}</p>
        <el-alert v-if="detail.recording_gap" :title="`归档不完整：${detail.recording_gap.reason}，至少 ${detail.recording_gap.omitted_at_least} 次更新未保存。最近一次：${time(detail.recording_gap.last_skipped_at)}。${detail.recording_gap.latest_not_recorded ? '当前展示内容不是最新收到的版本。' : '已恢复记录，期间遗漏的内容无法补齐。'}`" type="warning" :closable="false"/>
        <el-alert v-if="!detail.original_observed" title="未收到原始版本；历史违规摘录也无法还原完整原文。" type="info" :closable="false"/>
        <section v-for="revision in detail.revisions" :key="revision.id" class="archive-revision">
          <h3>{{ revision.is_edit ? '编辑版本' : '收到的版本' }} · {{ time(revision.event_at) }}</h3>
          <pre class="archive-body">{{ revision.display_text || revision.payload.text || revision.payload.caption || '（无文字内容）' }}</pre>
          <p v-if="revision.reasons.length">当时命中：{{ revision.reasons.join('；') }}</p>
          <details><summary>链接、媒体与消息元数据</summary><pre>{{ JSON.stringify(revision.payload, null, 2) }}</pre></details>
        </section>
      </template>
    </div>
  </el-drawer>
  <ArchiveStorageDialog :open="storageOpen" :group-id="groupId" @close="storageOpen = false" @saved="load(false)"/>
  <ArchiveRulePreviewDialog :open="sampleOpen" :group-id="groupId" :initial-ids="sampleIds" @close="sampleOpen = false"/>
</template>

<style scoped>
.archive-download{color:var(--el-color-primary);font-size:14px;padding:8px 0;text-decoration:underline}
.archive-excerpt{white-space:pre-wrap;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden}
.archive-detail{min-height:100px;overflow-wrap:anywhere}.archive-revision{border-top:1px solid #e3e9e4;margin-top:24px;padding-top:16px}
.archive-revision h3{font-size:14px}.archive-revision pre{white-space:pre-wrap;overflow-wrap:anywhere;max-width:100%;font:13px/1.8 "Microsoft YaHei",sans-serif}
.archive-revision details{font-size:13px;color:#657a6d}.archive-revision summary{cursor:pointer}
</style>
