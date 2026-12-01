<script setup lang="ts">
import { computed, ref } from 'vue'
import ViolationCorrectionDialog from '../components/ViolationCorrectionDialog.vue'
import DateRangeFilter from '../components/DateRangeFilter.vue'
import { actionContext } from '../actionContext'
import type { Violation } from '../types'
import { useRecords } from '../composables/useRecords'
import { api, label, time } from '../api'
import { useWorkspace } from '../workspace'
import { useRefresh } from '../composables/useRefresh'
import { operationError } from '../presentation'

const props = defineProps<{ groupId: number; refreshKey: number }>()
const selected = computed(() => props.groupId)
const correcting = ref<Violation | null>(null)
const { catalog, groups, confirmAction: submitAction } = useWorkspace()
const operationNames = computed(() => catalog.value!.operations)
const { rows, total, pagination, userFilter, dates, busy, error, load, filters } = useRecords<Violation>(() => props.groupId, 'violations')
async function confirmAction(row: Violation, action: string, title: string) {
  const group = groups.value.find(item => item.id === props.groupId)
  if (!group) return
  await submitAction(`/api/groups/${group.id}/violations/${row.id}/actions`, action, title, actionContext(group, action, row.user_id, row.sender_name))
  await load()
}
useRefresh(load, () => props.refreshKey)
</script>

<template>
<el-alert v-if="error" :title="error" type="error" show-icon class="error-banner" @close="error = ''"/>
<section class="panel" v-loading="busy">
<div class="panel-title">
<h2>违规记录</h2>
<span class="muted">已删除的 Telegram 消息无法原地恢复</span>
</div>
<form class="filterbar" aria-label="筛选违规记录" @submit.prevent="filters">
<el-input v-model="userFilter" placeholder="Telegram 用户 ID" aria-label="违规用户 ID" clearable/>
<DateRangeFilter v-model="dates"/>
<el-button type="primary" native-type="submit">查询</el-button>
</form>
<el-table :data="rows" empty-text="暂无违规记录">
<el-table-column label="时间 / 成员" min-width="180">
<template #default="{ row }">{{ time(row.created_at) }}<div class="cell-sub">{{ row.user_id }} {{ row.sender_chat ? '（频道身份）' : '' }}</div>
</template>
</el-table-column>
<el-table-column prop="sender_name" label="昵称及用户名" min-width="170"/>
<el-table-column prop="excerpt" label="消息摘录" min-width="200"/>
<el-table-column label="命中原因" min-width="180">
<template #default="{ row }">{{ row.reasons.join('；') }}</template>
</el-table-column>
<el-table-column label="执行结果" min-width="180">
<template #default="{ row }">
<p v-if="row.correction">已纠正：{{ row.correction.reason }}</p>
<div v-for="a in row.actions" :key="a.id">{{ operationNames[a.kind] || a.kind }}：{{ label(a.state) }}<small v-if="a.error">{{ operationError(a.error) }}</small>
</div>
</template>
</el-table-column>
<el-table-column label="纠正操作" width="120" fixed="right">
<template #default="{ row }">
<el-button size="small" @click="correcting = row">{{ row.correction ? '查看纠正' : '纠正误判' }}</el-button>
<el-button v-if="row.allowed_operations.includes('revoke_warning')" size="small" @click="confirmAction(row, 'revoke_warning', '撤销警告')">撤销警告</el-button>
<el-button v-if="row.allowed_operations.includes('unmute')" size="small" @click="confirmAction(row, 'unmute', '解除 PurrAI 禁言')">解禁言</el-button>
<el-button v-if="row.allowed_operations.includes('unban')" size="small" @click="confirmAction(row, 'unban', '解除 PurrAI 封禁')">解封禁</el-button>
</template>
</el-table-column>
</el-table>
<el-pagination v-model:current-page="pagination" :page-size="20" :total="total" layout="prev, pager, next, total" @current-change="load"/>
</section>
<ViolationCorrectionDialog :group-id="groupId" :violation="correcting" @close="correcting = null" @saved="load"/>
</template>
