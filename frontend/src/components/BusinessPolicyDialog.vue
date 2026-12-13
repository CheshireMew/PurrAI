<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../api'
import type { BusinessDocument, BusinessPolicy, BusinessRule } from '../businessPolicy'
import { actions, expression } from '../businessPolicy'
import { useWorkspace } from '../workspace'
import { usePreferences } from '../preferences'
import { combineTasks, useTask } from '../composables/useTask'
import { useLatestRequest } from '../composables/useLatestRequest'
import { useDraftClose } from '../composables/useDraftClose'
import { usePreviewResult } from '../composables/usePreviewResult'
import ConditionEditor from './ConditionEditor.vue'
import TextStepsEditor from './TextStepsEditor.vue'
import RecognitionEditor from './RecognitionEditor.vue'
import ReasonPolicyEditor from './ReasonPolicyEditor.vue'
import { reasonCategoryLabels } from '../businessPolicy'

function reasonLabels(categories: string[] = []) { return categories.map(key => reasonCategoryLabels[key] || key).join('；') }

const props = defineProps<{ open: boolean; groupId: number }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const dialog = computed({ get: () => props.open, set: value => { if (!value) emit('close') } })
const { mutations } = useWorkspace()
const local = usePreferences()
const tasks = useTask(), reads = useLatestRequest(), safe = tasks.safe
const { busy, error } = combineTasks(tasks, reads)
const baseline = ref<BusinessPolicy | null>(null), document = ref<BusinessDocument | null>(null)
const tab = ref('rules'), stageId = ref('advertising'), ruleId = ref(''), conditionId = ref(''), viewId = ref('')
const tabs = computed(() => [
  'rules', 'conditions', 'views',
  ...(document.value?.reason_policy ? ['reason-policy'] : []),
  ...(document.value?.recognition ? ['recognition'] : []),
  ...(document.value?.ai_review_instructions !== undefined ? ['ai-review'] : []),
])
watch(tab, value => { if (document.value && tabs.value.includes(value)) local.save('policy.tab', value) })
const stage = computed(() => document.value?.stages.find(item => item.id === stageId.value))
const rule = computed(() => stage.value?.rules.find(item => item.id === ruleId.value))
const condition = computed(() => document.value?.conditions.find(item => item.id === conditionId.value))
const view = computed(() => document.value?.views.find(item => item.id === viewId.value))
const sample = ref({ text: '', sender_name: '', source_title: '', contact: false, contact_name: '', direct: false, has_document: false, custom_emoji_count: 0 })
type Preview = { reasons: string[]; name_reasons: string[]; ban_member: boolean; mute_member: boolean; delete_message: boolean; chat_reasons: string[]; utility_command?: boolean; command_candidate?: string; reason_categories?: string[]; output_reasons?: string[]; advertised_targets?: string[] }
const { result, run: runPreview, invalidate } = usePreviewResult<{ before: Preview; after: Preview; changed: boolean }>(() => [document.value, sample.value, props.groupId, props.open])
const dirty = computed(() => !!baseline.value && JSON.stringify(document.value) !== JSON.stringify(baseline.value.document))
const { requestClose } = useDraftClose(() => dirty.value, () => emit('close'), () => busy.value, () => props.open)
async function load() {
  await reads.run(() => api<BusinessPolicy>('/api/settings/business-policy'), response => {
    baseline.value = response; document.value = structuredClone(response.document)
    tab.value = local.choice('policy.tab', tabs.value, 'rules')
    const stages = response.document.stages.map(item => item.id)
    stageId.value = local.choice('policy.stage', stages, stages.includes('advertising') ? 'advertising' : stages[0] || '')
    conditionId.value = response.document.conditions[0]?.id || ''; viewId.value = response.document.views[0]?.id || ''
    ruleId.value = stage.value?.rules[0]?.id || ''; invalidate()
  })
}
watch(() => props.open, open => { if (open) { baseline.value = null; document.value = null; error.value = ''; void load() } else reads.cancel() }, {flush: 'sync'})
watch(stageId, value => {
  if (stage.value) local.save('policy.stage', value)
  ruleId.value = stage.value?.rules[0]?.id || ''
})
function addRule() {
  if (!stage.value) return
  const item: BusinessRule = { id: 'rule-' + crypto.randomUUID(), title: '新规则', reason: '新规则命中', enabled: true,
    action: stage.value.id.startsWith('chat_') ? 'exclude' : 'delete', advertiser_cooldown: false, condition: expression() }
  stage.value.rules.push(item); ruleId.value = item.id
}
function removeRule() {
  if (!stage.value || !rule.value) return
  stage.value.rules = stage.value.rules.filter(item => item.id !== ruleId.value); ruleId.value = stage.value.rules[0]?.id || ''
}
function addCondition() {
  if (!document.value) return
  conditionId.value = 'condition-' + crypto.randomUUID()
  document.value.conditions.push({ id: conditionId.value, title: '新公共条件', enabled: true, condition: expression() })
}
function addView() {
  if (!document.value) return
  viewId.value = 'view-' + crypto.randomUUID()
  document.value.views.push({ id: viewId.value, title: '新文本处理', source: 'text', steps: [] })
}
function moveRule(delta: number) {
  if (!stage.value) return
  const index = stage.value.rules.findIndex(item => item.id === ruleId.value), target = index + delta
  if (index < 0 || target < 0 || target >= stage.value.rules.length) return
  stage.value.rules.splice(target, 0, stage.value.rules.splice(index, 1)[0]!)
}
async function preview() {
  await safe(async () => {
    const { custom_emoji_count: count, ...input } = sample.value
    const payload = JSON.stringify({ group_id: props.groupId, document: document.value, ...input,
      text: '🔥'.repeat(count) + input.text,
      entities: Array.from({ length: count }, (_, index) => ({ type: 'custom_emoji', offset: index * 2, length: 2, custom_emoji_id: `preview-${index}` })) })
    await runPreview(() => api('/api/settings/business-policy/preview', { method: 'POST', body: payload }))
  })
}
async function save() {
  await safe(async () => {
    const sent = JSON.stringify(document.value)
    const saved = await mutations.submit<BusinessPolicy>('/api/settings/business-policy', 'PUT',
      { document: document.value }, baseline.value?.version, '保存业务规则')
    baseline.value = saved
    if (JSON.stringify(document.value) === sent) document.value = structuredClone(saved.document)
    ElMessage.success('业务规则已保存，后续识别和处罚复核立即使用新规则'); emit('saved')
  })
}
function conclusion(value: Preview) {
  return [value.ban_member ? '删除并永久封禁' : value.mute_member ? '删除并永久禁言' : value.delete_message ? '只删除消息' : '不处罚',
    value.chat_reasons.length ? '排除聊天' : '允许进入聊天'].join('；')
}
</script>

<template>
<el-dialog v-model="dialog" title="业务组合规则" class="business-policy-dialog form-dialog" top="3vh" width="min(1120px, 96vw)" :before-close="requestClose" :close-on-click-modal="false" destroy-on-close>
<p>这些配置由所有群共用。广告规则沿用各群的广告检查开关；口令识别和机器人输出限制单独生效。保存前可比较当前配置和草稿。</p>
<el-alert v-if="error" :title="error" type="error" show-icon @close="error = ''"/>
<div v-if="document" v-loading="busy">
<el-tabs v-model="tab">
<el-tab-pane name="rules" label="识别规则">
  <div class="stage-line"><el-select v-model="stageId" aria-label="业务规则组"><el-option v-for="item in document.stages" :key="item.id" :value="item.id" :label="item.title"/></el-select><el-switch v-if="stage" v-model="stage.enabled" active-text="启用规则组" aria-label="启用业务规则组"/></div>
  <template v-if="stage">
    <div class="policy-columns"><div class="rule-list"><el-button @click="addRule">添加组合规则</el-button><button v-for="item in stage.rules" :key="item.id" type="button" :class="{ chosen: item.id === ruleId }" @click="ruleId = item.id">{{ item.title }}<span>{{ item.enabled ? actions[item.action] : '已停用' }}</span></button></div>
    <el-form v-if="rule" label-position="top" class="rule-form">
      <el-form-item label="规则名称"><el-input v-model="rule.title" aria-label="业务规则名称" maxlength="160"/></el-form-item>
      <div class="stage-line"><el-switch v-model="rule.enabled" active-text="启用本条规则" aria-label="启用业务规则"/><el-select v-model="rule.action" aria-label="业务规则处置"><el-option v-for="action in stage.id.startsWith('chat_') ? ['exclude'] : ['delete', 'mute', 'ban']" :key="action" :value="action" :label="actions[action]"/></el-select></div>
      <el-form-item label="命中条件"><ConditionEditor v-model="rule.condition" :document="document"/></el-form-item>
      <el-form-item label="命中说明"><el-input v-model="rule.reason" aria-label="业务规则命中说明" maxlength="500"/></el-form-item>
      <el-form-item v-if="stage.id === 'message_structure'" label="命中后学习表情包"><el-switch v-model="rule.learn_emoji_packs" aria-label="命中后自动加入表情包黑名单"/></el-form-item>
      <el-form-item label="命中后暂停回复该账号"><el-switch v-model="rule.advertiser_cooldown" aria-label="规则触发账号冷却"/></el-form-item>
      <el-form-item label="说明末尾附加的文本"><el-select :model-value="rule.reason_field || ''" aria-label="命中说明附加文本" @change="$event ? rule.reason_field = $event : delete rule.reason_field"><el-option value="" label="不附加文本"/><el-option v-for="item in document.views" :key="item.id" :value="item.id" :label="item.title"/></el-select></el-form-item>
      <div class="stage-line"><el-button @click="moveRule(-1)">提前检查</el-button><el-button @click="moveRule(1)">延后检查</el-button><el-button @click="removeRule">移除此规则</el-button></div>
    </el-form><el-empty v-else description="本组没有识别规则"/></div>
    <el-collapse><el-collapse-item title="规则组顺序与公共豁免条件" name="stage">
      <el-input v-model="stage.title" aria-label="规则组名称"/><el-checkbox v-model="stage.first_match">命中首条后停止本组检查</el-checkbox>
      <el-select v-model="stage.before" multiple aria-label="先检查的规则组"><el-option v-for="item in document.stages.filter(item => item.id !== stageId && item.id.startsWith('chat_') === stage!.id.startsWith('chat_'))" :key="item.id" :value="item.id" :label="item.title"/></el-select>
      <ConditionEditor v-model="stage.condition" :document="document"/>
    </el-collapse-item></el-collapse>
  </template>
</el-tab-pane>
<el-tab-pane name="conditions" label="公共条件与豁免">
  <el-select v-model="conditionId" aria-label="公共条件"><el-option v-for="item in document.conditions" :key="item.id" :value="item.id" :label="item.title"/></el-select>
  <template v-if="condition"><el-input v-model="condition.title" aria-label="公共条件名称"/><el-switch v-model="condition.enabled" active-text="启用公共条件"/><ConditionEditor v-model="condition.condition" :document="document"/></template>
  <el-button @click="addCondition">添加公共条件</el-button>
</el-tab-pane>
<el-tab-pane name="views" label="文本处理">
  <el-select v-model="viewId" aria-label="文本处理视图"><el-option v-for="item in document.views" :key="item.id" :value="item.id" :label="item.title"/></el-select>
  <template v-if="view"><el-input v-model="view.title" aria-label="文本处理名称"/><el-select v-model="view.source" aria-label="处理前的文本"><el-option value="text" label="原始文本"/><el-option v-for="item in document.views.filter(item => item.id !== viewId)" :key="item.id" :value="item.id" :label="item.title"/></el-select><TextStepsEditor v-model="view.steps"/></template>
  <el-button @click="addView">添加文本处理</el-button>
</el-tab-pane>
<el-tab-pane v-if="document.reason_policy" name="reason-policy" label="历史判定分类">
  <ReasonPolicyEditor v-model="document.reason_policy"/>
</el-tab-pane>
<el-tab-pane v-if="document.recognition" name="recognition" label="口令与目标识别">
  <RecognitionEditor v-model="document.recognition"/>
</el-tab-pane>
<el-tab-pane v-if="document.ai_review_instructions !== undefined" name="ai-review" label="AI 审核标准">
  <el-input v-model="document.ai_review_instructions" type="textarea" :rows="10" maxlength="8000" show-word-limit aria-label="AI 审核标准"/>
  <p>用于新消息与历史样本的 AI 审核；数据边界和返回格式由程序保持一致。</p>
</el-tab-pane>
</el-tabs>
<section class="draft-preview">
<h3>比较当前规则和草稿</h3>
<el-input v-model="sample.sender_name" aria-label="业务规则测试昵称" placeholder="昵称及用户名"/>
<el-input v-model="sample.text" type="textarea" :rows="3" aria-label="业务规则测试正文" placeholder="测试正文"/>
<el-input v-model="sample.source_title" aria-label="业务规则测试转发来源" placeholder="转发来源标题，可留空"/>
<div class="stage-line"><label>试跑自定义表情数量</label><el-input-number v-model="sample.custom_emoji_count" :min="0" :max="1000" :precision="0" aria-label="试跑自定义表情数量"/></div>
<div class="stage-line"><el-checkbox v-model="sample.direct">用户直接提问</el-checkbox><el-checkbox v-model="sample.contact">附带联系人</el-checkbox><el-checkbox v-model="sample.has_document">附带文件</el-checkbox><el-input v-if="sample.contact" v-model="sample.contact_name" aria-label="业务规则测试联系人" placeholder="联系人名称"/><el-button :loading="busy" @click="preview">比较规则草稿</el-button></div>
<div v-if="result" class="preview-columns"><div v-for="(value, name) in { '当前规则': result.before, '草稿规则': result.after }" :key="name"><h4>{{ name }}</h4><p>{{ conclusion(value) }}</p><p>{{ [...value.reasons, ...value.name_reasons, ...value.chat_reasons].filter((reason, index, items) => items.indexOf(reason) === index).join('；') || '未命中规则' }}</p><p v-if="tab === 'reason-policy'">匹配用途：{{ reasonLabels(value.reason_categories) || '未命中' }}</p><template v-if="tab === 'recognition'"><p>{{ value.utility_command ? '识别为直接忽略的功能口令' : '未命中直接忽略的功能口令' }}</p><p>可学习口令：{{ value.command_candidate || '无' }}</p><p>机器人输出限制：{{ value.output_reasons?.join('；') || '未命中' }}</p><p>提取的广告目标：{{ value.advertised_targets?.join('；') || '无' }}</p></template></div></div>
</section>
</div>
<template #footer><span v-if="dirty" class="unsaved">草稿尚未保存</span><el-button :disabled="busy" @click="requestClose">关闭</el-button><el-button type="primary" :disabled="!document || !dirty" :loading="busy" @click="save">保存业务规则</el-button></template>
</el-dialog>
</template>
<style scoped>
:global(.business-policy-dialog) { max-height: 94dvh; display: flex; flex-direction: column; margin-bottom: 3vh }
:global(.business-policy-dialog .el-dialog__body) { min-height: 0; overflow-y: auto }
:global(.business-policy-dialog .el-dialog__header), :global(.business-policy-dialog .el-dialog__footer) { flex-shrink: 0 }
.stage-line { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin: 10px 0 }.stage-line .el-select { width: 280px }
.policy-columns { display: grid; grid-template-columns: 230px minmax(0, 1fr); gap: 16px; margin: 16px 0 }
.rule-list { display: flex; flex-direction: column; gap: 8px; max-height: 650px; overflow-y: auto }
.rule-list > button:not(.el-button) { text-align: left; background: var(--el-fill-color-blank); border: 1px solid var(--el-border-color); border-radius: 8px; padding: 10px; color: var(--el-text-color-primary); cursor: pointer; overflow-wrap: anywhere }
.rule-list > button.chosen { border-color: var(--el-color-primary); background: var(--el-color-primary-light-9) }.rule-list span { display: block; color: var(--el-text-color-secondary); margin-top: 4px; font-size: 12px }
.rule-form { min-width: 0 }.rule-form :deep(.el-form-item__content) { display: block }.draft-preview { border-top: 1px solid var(--el-border-color); margin-top: 20px; padding-top: 10px; display: grid; gap: 8px }
.preview-columns { display: grid; grid-template-columns: 1fr 1fr; gap: 12px }.preview-columns > div { background: var(--el-fill-color-light); border-radius: 8px; padding: 12px; overflow-wrap: anywhere }.unsaved { margin-right: 12px; color: var(--el-text-color-secondary) }
:deep(.el-tab-pane) > .el-input, :deep(.el-tab-pane) > .el-select { margin: 8px 0 }
@media(max-width: 700px) { .policy-columns, .preview-columns { grid-template-columns: 1fr }.rule-list { max-height: 180px }.stage-line .el-select { width: 100% } }
</style>
