<script setup lang="ts">
import { reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { Rule } from '../types'
import RuleEditor from '../components/RuleEditor.vue'
import BusinessPolicyDialog from '../components/BusinessPolicyDialog.vue'
import AdvertisementSamples from '../components/AdvertisementSamples.vue'
import { useRecords } from '../composables/useRecords'
import { usePreview } from '../composables/usePreview'
import { time } from '../api'
import { ruleContent } from '../presentation'
import { useWorkspace } from '../workspace'
import { useRefresh } from '../composables/useRefresh'

const props = defineProps<{ groupId: number; refreshKey: number }>()
const { catalog, me, mutations } = useWorkspace()
const query = reactive({ query: '', kind: '', enabled: '', source: '' })
const applied = reactive({ ...query })
const { rows, total, pagination, busy, error, safe, load, filters } = useRecords<Rule>(
  () => props.groupId, 'rules/query', () => ({ ...applied }),
  values => { Object.assign(query, values); Object.assign(applied, values) },
  { kind: Object.keys(catalog.value?.rules?.kinds ?? {}), enabled: ['true', 'false'], source: ['shared', 'local', 'learned'] })
const selected = ref<Rule[]>([])
const detail = ref<Rule | null>(null), switching = ref('')
async function toggleRule(row: Rule, enabled: boolean) {
  switching.value = row.id!
  try {
    await safe(async () => {
      await mutations.submit(`/api/groups/${props.groupId}/rules/${row.id}`, 'PUT', { ...row, enabled }, row.version, '切换本群规则')
      await load()
    })
  } finally { switching.value = '' }
}
async function search() { Object.assign(applied, query); selected.value = []; await filters() }
async function changeSelected(enabled: boolean, scope = 'local') {
  try { await ElMessageBox.confirm(`确认${enabled ? '启用' : '停用'}选中的 ${selected.value.length} 条${scope === 'global' ? '通用' : '本群'}规则？${scope === 'global' ? '其他仍继承的群也会受影响。' : ''}`, '批量修改规则', { confirmButtonText: '确认修改', cancelButtonText: '取消' }) } catch { return }
  await safe(async () => {
    await mutations.submit(`/api/groups/${props.groupId}/rules/batch`, 'POST', {
      versions: Object.fromEntries(selected.value.map(rule => [rule.id, rule.version])), enabled, scope,
    }, undefined, '批量启停规则')
    selected.value = []; await load(); ElMessage.success('已保存选中规则')
  })
}
const editorOpen = ref(false), editingRule = ref<Rule | null>(null)
const businessOpen = ref(false)
const { input: previewInput, reasons: previewReasons, preview: runPreview } = usePreview(() => props.groupId, () => [rows.value, props.refreshKey])
function edit(row: Rule | null = null) { editingRule.value = row; editorOpen.value = true }
function focusPreview() {
  const section = document.getElementById('rule-preview') as HTMLDetailsElement | null
  if (section) section.open = true
  section?.scrollIntoView({ block: 'start' })
  section?.querySelector('textarea')?.focus({ preventScroll: true })
}
async function preview() { await safe(() => runPreview()) }
useRefresh(load, () => props.refreshKey)
</script>

<template>
<el-alert v-if="error" :title="error" type="error" show-icon class="error-banner" @close="error = ''"/>

<section class="panel" v-loading="busy">
<div class="panel-title">
<h2>本群广告规则</h2>
<div class="panel-actions">
<AdvertisementSamples :group-id="groupId"/>
<el-button @click="focusPreview">测试消息</el-button>
<el-button v-if="me?.root" @click="businessOpen = true">管理业务规则</el-button>
<el-button type="primary" @click="edit()">添加规则</el-button>
</div>
</div>
<form class="filterbar" @submit.prevent="search">
<el-input v-model="query.query" aria-label="搜索规则" placeholder="搜索规则内容" clearable/>
<el-select v-model="query.kind" aria-label="规则类型筛选" placeholder="全部类型" clearable><el-option v-for="(name, kind) in catalog?.rules?.kinds" :key="kind" :value="kind" :label="name"/></el-select>
<el-select v-model="query.enabled" aria-label="规则状态筛选" placeholder="全部状态" clearable><el-option value="true" label="已开启"/><el-option value="false" label="已关闭"/></el-select>
<el-select v-model="query.source" aria-label="规则来源筛选" placeholder="全部来源" clearable><el-option value="shared" label="继承通用"/><el-option value="local" label="本群设置"/><el-option value="learned" label="自动学习"/></el-select>
<el-button native-type="submit">查询规则</el-button>
</form>
<div v-if="selected.length" class="filterbar"><span>已选 {{ selected.length }} 条</span><el-button @click="changeSelected(true)">本群启用</el-button><el-button @click="changeSelected(false)">本群停用</el-button><el-button v-if="me?.root" @click="changeSelected(false, 'global')">停用通用规则</el-button></div>
<el-table :data="rows" row-key="id" empty-text="没有匹配的规则" @selection-change="selected = $event">
<el-table-column type="selection" width="45"/>
<el-table-column label="类型" width="150">
<template #default="{ row }">{{ row.kind_label || catalog?.rules?.kinds[row.kind] || row.kind }}</template>
</el-table-column>
<el-table-column label="内容" min-width="220"><template #default="{ row }">{{ ruleContent(row) }}</template></el-table-column>
<el-table-column label="命中后处理" min-width="230">
<template #default="{ row }">{{ row.consequence_short || row.consequence || '按规则设置处理' }}</template>
</el-table-column>
<el-table-column label="本群开关" width="110">
<template #default="{ row }">
<el-switch :model-value="row.enabled" inline-prompt active-text="开" inactive-text="关" :aria-label="`本群使用 ${ruleContent(row)}`" :loading="switching === row.id" :disabled="busy" @change="toggleRule(row, Boolean($event))"/>
</template>
</el-table-column>
<el-table-column label="操作" width="130" fixed="right">
<template #default="{ row }">
<div class="rule-actions">
<el-button text @click="edit(row)">编辑</el-button>
<el-button text @click="detail = row">详情</el-button>
</div>
</template>
</el-table-column>
</el-table>
<el-pagination v-model:current-page="pagination" :page-size="20" :total="total" layout="prev, pager, next, total" @current-change="load"/>
</section>
<details id="rule-preview" class="panel preview-panel">
<summary>试一条消息</summary>
<p class="muted">仅测试，不发送消息或执行处罚。</p>
<el-input v-model="previewInput.sender_name" aria-label="测试昵称及用户名" placeholder="测试昵称 @username"/>
<el-input v-model="previewInput.text" type="textarea" :rows="3" placeholder="输入要测试的消息，例如包含链接的推广文案" aria-label="规则测试消息"/>
<div class="preview-options">
<el-checkbox v-model="previewInput.newcomer">新成员限制期</el-checkbox>
<el-checkbox v-model="previewInput.contact">包含联系人</el-checkbox>
<el-checkbox v-model="previewInput.forwarded">用户或频道转发</el-checkbox>
<span>窗口内重复次数</span>
<el-input-number v-model="previewInput.repeats" aria-label="窗口内重复次数" :min="0" :max="100"/>
<span>近似内容次数</span>
<el-input-number v-model="previewInput.similar" aria-label="近似内容次数" :min="0" :max="100"/>
<span>连续发送次数</span>
<el-input-number v-model="previewInput.burst" aria-label="连续发送次数" :min="0" :max="100"/>
<el-button type="primary" :loading="busy" @click="preview">测试规则</el-button>
</div>
<el-alert v-if="previewReasons !== null" :type="previewReasons.length ? 'warning' : 'success'" :title="previewReasons.length ? previewReasons.join('；') : '未命中当前规则'" :closable="false"/>
</details>

<el-drawer :model-value="!!detail" title="规则详情" size="min(560px, 94vw)" @close="detail = null">
<template v-if="detail">
<h3 class="rule-value">{{ ruleContent(detail) }}</h3>
<dl class="rule-detail">
<div><dt>本群开关</dt><dd>{{ detail.enabled ? '已开启' : '已关闭' }}</dd></div>
<div><dt>匹配方式</dt><dd>{{ detail.matching_label || catalog?.rules?.modes[detail.mode] }}</dd></div>
<div><dt>命中后处理</dt><dd>{{ detail.consequence }}</dd></div>
<div><dt>来源</dt><dd>{{ detail.inherited ? '通用规则' : '本群设置' }}{{ detail.origin === 'learned' ? ' · 自动学习' : '' }}</dd></div>
</dl>
<details class="secondary-details"><summary>命中与来源记录</summary>
<p>命中 {{ detail.hit_count || 0 }} 条 · 最近 {{ time(detail.last_hit_at || 0) }}</p>
<p v-for="source in detail.sources || []" :key="`${source.group_id}:${source.message_id}`">群 {{ source.origin_group_id || source.group_id }} · 消息 {{ source.origin_message_id || source.message_id }} · {{ time(source.created_at) }}{{ source.withdrawn ? '（已纠正）' : '' }}</p>
</details>
</template>
</el-drawer>

<RuleEditor :open="editorOpen" :rule="editingRule" :rules="rows" :group-id="groupId" @close="editorOpen = false" @saved="load"/>
<BusinessPolicyDialog v-if="me?.root" :open="businessOpen" :group-id="groupId" @close="businessOpen = false" @saved="load"/>
</template>

<style scoped>
.rule-value, .rule-detail dd { overflow-wrap: anywhere; }
.rule-detail { display: grid; gap: 18px; margin: 24px 0; }
.rule-detail > div { display: grid; grid-template-columns: 90px minmax(0, 1fr); gap: 12px; }
.rule-detail dt { color: var(--muted); }
.rule-detail dd { margin: 0; }
.rule-actions { display: flex; gap: 4px; white-space: nowrap; }
.rule-actions .el-button { margin: 0; padding-inline: 4px; }
</style>
