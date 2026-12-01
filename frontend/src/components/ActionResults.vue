<script setup lang="ts">
import { computed } from 'vue'
import { label } from '../api'
import { operationError, statusTone } from '../presentation'
import { useWorkspace } from '../workspace'
import type { ActionRow } from '../actionTracker'
const { actionTracker, actionRequests, retryAction, mutations, retryMutation, catalog, groups } = useWorkspace()
const actions = computed(() => actionTracker.items)
function description(action: ActionRow) {
  if (action.context) return [action.context.group_title, action.context.user_name || (action.context.user_id ? `成员 ${action.context.user_id}` : ''), catalog.value?.operations[action.context.action] || action.context.action].filter(Boolean).join(' · ')
  return [action.group_id ? groups.value.find(group => group.id === action.group_id)?.title || '群' : '',
    action.user_id ? `成员 ${action.user_id}` : '', catalog.value?.operations[action.kind || ''] || action.kind,
  ].filter(Boolean).join(' · ')
}
</script>

<template>
<section v-if="actions.length || actionRequests.items.length || mutations.items.length" class="panel action-results" aria-live="polite" aria-relevant="additions text">
<h2>本次提交的操作</h2>
<div v-for="request in mutations.items" :key="request.id" class="action-line">
<span>{{ request.title }}</span><el-tag type="warning">{{ operationError(request.error) || '正在提交' }}</el-tag>
<el-button v-if="request.error" size="small" @click="retryMutation(request)">确认提交结果</el-button>
</div>
<div v-for="request in actionRequests.items" :key="request.body.request_id" class="action-line">
<strong class="action-context">{{ request.context ? [request.context.group_title, request.context.user_name || request.context.user_id, catalog?.operations[request.body.action] || request.body.action].filter(Boolean).join(' · ') : catalog?.operations[request.body.action] || request.body.action }}</strong>
<el-tag type="warning">提交结果待确认</el-tag>
<small>{{ operationError(request.error) || '正在提交' }}</small>
<el-button v-if="request.error" size="small" @click="retryAction(request)">确认提交结果</el-button>
</div>
<div v-for="a in actions" :key="a.id" class="action-line">
<strong class="action-context">{{ description(a) }}</strong>
<el-tag :type="statusTone(a.state)">{{ label(a.state) }}</el-tag>
<small v-if="a.summary">共 {{ a.summary.total }} 项：成功 {{ a.summary.succeeded }}，等待 {{ a.summary.pending }}，失败 {{ a.summary.failed }}，取消 {{ a.summary.cancelled }}</small>
<small>{{ operationError(a.tracking_error || a.error) || (a.state === 'pending' ? '正在执行' : '') }}</small>
<a v-if="a.payload?.invite_link" :href="a.payload.invite_link" target="_blank" rel="noopener">{{ a.payload.invite_link }}</a>
</div>
</section>
</template>
