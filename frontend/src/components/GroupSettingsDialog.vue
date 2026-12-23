<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import type { ChatStatus, Group, GroupSettings, SharedPolicy } from '../types'
import { useWorkspace } from '../workspace'
import { preferences } from '../preferences'
import { combineTasks, useTask } from '../composables/useTask'
import { useLatestRequest } from '../composables/useLatestRequest'
import { useDraftClose } from '../composables/useDraftClose'
import EmergencyProtection from './EmergencyProtection.vue'
import { settingOptions, settingValue } from '../settingPresentation'

const props = defineProps<{ group: Group | null; sharedBaseline?: SharedPolicy | null }>()
const sharedMode = computed(() => props.group?.id === 0)
const commonBaseline = ref<SharedPolicy | null>(null)
const emit = defineEmits<{ close: []; saved: [] }>()
const { me, catalog, groups, reloadGroups, mutations } = useWorkspace()
const actions = useTask(), { busy, safe } = actions
const inheritanceReads = useLatestRequest(), statusReads = useLatestRequest()
const { error } = combineTasks(actions, inheritanceReads)
const dialog = ref(false), editingId = ref('')
const activeTab = ref('verification')
const settingsTabs = [
  { name: 'verification', label: '入群验证' }, { name: 'moderation', label: '防广告' },
  { name: 'chat', label: '群聊天' }, { name: 'emoji', label: '状态表情' }, { name: 'archive', label: '消息归档' },
  { name: 'inheritance', label: '继承与恢复' },
  { name: 'protection', label: '联合刷屏与应急' },
  { name: 'policy', label: '审核与提醒' },
]
const primaryTabs = ['verification', 'moderation', 'chat']
const tabNames = settingsTabs.map(tab => tab.name)
watch(activeTab, value => {
  if (props.group && tabNames.includes(value)) preferences(me.value?.id, props.group.id).save('settings.tab', value)
}, { flush: 'sync' })
const moreTabs = settingsTabs.filter(tab => !primaryTabs.includes(tab.name))
const visibleTabs = computed(() => settingsTabs.filter(tab => primaryTabs.includes(tab.name) || tab.name === activeTab.value))
const policyNumbers = ['notice_seconds', 'ai_ad_window_hours', 'ai_ad_limit', 'spam_mute_seconds',
  'media_newcomer_days', 'chat_advertiser_cooldown_seconds', 'chat_evidence_hours', 'chat_command_min_users',
  'chat_min_opening_chars', 'chat_repeat_hours'] as const
const chatTimingNumbers = ['chat_message_max_age_seconds', 'chat_context_hours', 'chat_dialogue_seconds', 'chat_burst_seconds'] as const
const chatIntervals = ['chat_interval', 'chat_followup_interval', 'chat_silent_interval'] as const
const copySettings = (value: GroupSettings): GroupSettings => JSON.parse(JSON.stringify(value))
const form = reactive<GroupSettings>(copySettings(catalog.value!.settings.defaults))
const identityNamesText = computed({ get: () => form.identity_names.join('\n'),
  set: (value: string) => { form.identity_names = value.split(/\r?\n/).map(v => v.trim()).filter(Boolean) } })
const settingsBaseline = ref<GroupSettings>(copySettings(catalog.value!.settings.defaults))
const baselineOverrides = ref<string[]>([])
const emojiPacksText = ref(''), chatPacksText = ref(''), antifraudPacksText = ref('')
const ignoredChatText = ref('')
const noReplyUsersText = ref('')
const commandExceptionsText = ref('')
const allowedLinksText = ref('')
const stagedReset = ref<(keyof GroupSettings)[]>([])
const resetValues = ref<Partial<GroupSettings>>({})
function draftSettings(): GroupSettings {
  return { ...form,
    chat_sticker_packs: chatPacksText.value.split(/[\s,，]+/).filter(Boolean),
    chat_antifraud_packs: antifraudPacksText.value.split(/[\s,，]+/).filter(Boolean),
    chat_ignored_texts: ignoredChatText.value.split(/\r?\n/).map(text => text.trim()).filter(Boolean),
    chat_no_reply_user_ids: noReplyUsersText.value.split(/[\s,，]+/).filter(Boolean).map(Number),
    chat_command_exceptions: commandExceptionsText.value.split(/\r?\n/).map(text => text.trim()).filter(Boolean),
    telegram_allowed_links: allowedLinksText.value.split(/\s+/).filter(Boolean),
  }
}
function syncTextFields() {
  chatPacksText.value = form.chat_sticker_packs.join('\n')
  antifraudPacksText.value = form.chat_antifraud_packs.join('\n')
  ignoredChatText.value = form.chat_ignored_texts.join('\n')
  noReplyUsersText.value = form.chat_no_reply_user_ids.join('\n')
  commandExceptionsText.value = form.chat_command_exceptions.join('\n')
  allowedLinksText.value = form.telegram_allowed_links.join('\n')
}
const pendingReset = computed(() => {
  const draft = draftSettings()
  return stagedReset.value.filter(key => JSON.stringify(draft[key]) === JSON.stringify(resetValues.value[key]))
})
const dirty = computed(() => !!emojiPacksText.value.trim() || stagedReset.value.length > 0 || JSON.stringify(draftSettings()) !== JSON.stringify(settingsBaseline.value))
const { requestClose } = useDraftClose(() => dirty.value, () => { dialog.value = false }, () => busy.value, () => dialog.value)
const chatStatus = ref<Partial<ChatStatus>>({})
const inheritance = ref<{ defaults: GroupSettings; settings: GroupSettings; overrides: string[] } | null>(null)
const inheritedRows = computed(() => Object.keys(form).map(key => ({ key: key as keyof GroupSettings,
  label: catalog.value!.settings.labels?.[key] || key })))
const sourceLabel = (key: keyof GroupSettings) => pendingReset.value.includes(key) ? '保存后跟随通用' : inheritance.value?.overrides.includes(key) ? '本群设置' : '跟随通用'
type NumericKey = { [K in keyof GroupSettings]: GroupSettings[K] extends number ? K : never }[keyof GroupSettings]
type BooleanKey = { [K in keyof GroupSettings]: GroupSettings[K] extends boolean ? K : never }[keyof GroupSettings]
const verificationKeys = new Set(['join_requests', 'verification_enabled', 'verification_timeout', 'max_attempts', 'failure_ban_seconds'])
const sectionFor = (key: string) => /^(coordinated_|raid_|emergency_)/.test(key) ? 'protection' : key === 'archive_enabled' ? 'archive' : verificationKeys.has(key) ? 'verification' : 'moderation'
const numericSettings = computed(() => (Object.entries(catalog.value!.settings.numbers) as [NumericKey, string][]).filter(([key]) => sectionFor(key) === activeTab.value))
const boolSettings = computed(() => (Object.entries(catalog.value!.settings.booleans) as [BooleanKey, string][]).filter(([key]) => sectionFor(key) === activeTab.value))
const bounds = (key: keyof GroupSettings) => catalog.value!.settings.fields[key]
watch(() => props.group, group => {
  inheritanceReads.cancel(); statusReads.cancel()
  if (!group) { dialog.value = false; return }
  editingId.value = String(group.id)
  commonBaseline.value = props.sharedBaseline ? JSON.parse(JSON.stringify(props.sharedBaseline)) : null
  activeTab.value = preferences(me.value?.id, group.id).choice('settings.tab', tabNames, 'verification')
  Object.assign(form, copySettings({ ...catalog.value!.settings.defaults, ...group.settings }))
  settingsBaseline.value = copySettings({ ...form })
  baselineOverrides.value = [...(group.setting_overrides || [])]
  stagedReset.value = []; resetValues.value = {}
  emojiPacksText.value = ''; chatPacksText.value = form.chat_sticker_packs.join('\n')
  antifraudPacksText.value = form.chat_antifraud_packs.join('\n'); chatStatus.value = {}; error.value = ''
  ignoredChatText.value = form.chat_ignored_texts.join('\n')
  noReplyUsersText.value = form.chat_no_reply_user_ids.join('\n')
  commandExceptionsText.value = form.chat_command_exceptions.join('\n')
  allowedLinksText.value = form.telegram_allowed_links.join('\n')
  dialog.value = true
  inheritance.value = null
  if (group.id !== 0) {
    void inheritanceReads.run(() => api<{ defaults: GroupSettings; settings: GroupSettings; overrides: string[] }>(`/api/groups/${group.id}/settings/inheritance`),
      data => { inheritance.value = data }, () => { inheritanceReads.error.value = '暂时无法读取设置继承来源，可重新打开重试' })
    void statusReads.run(() => api<ChatStatus>(`/api/groups/${group.id}/chat`), data => { chatStatus.value = data },
      () => { chatStatus.value = { error: '暂时无法读取聊天服务状态' } })
  }
}, { immediate: true })
watch(dialog, value => { if (!value) { inheritanceReads.cancel(); statusReads.cancel(); emit('close') } }, {flush: 'sync'})
async function changeEmojiPacks(operation: 'add' | 'remove' | 'clear', pack?: string) {
  if (operation === 'clear') {
    try { await ElMessageBox.confirm('清空本群的状态表情包黑名单？已有封禁或禁言不会自动解除。', '清空名单', { confirmButtonText: '确认清空', cancelButtonText: '取消' }) }
    catch { return }
  }
  const id = editingId.value
  await safe(async () => {
    const packs = operation === 'add' ? emojiPacksText.value.split(/[\s,，]+/).filter(Boolean) : pack ? [pack] : []
    if (operation === 'add' && !packs.length) throw new Error('请填写要新增的表情包链接')
    if (sharedMode.value) {
      const old = form.emoji_status_blocked_packs
      const names = packs
      const updated = operation === 'add' ? [...new Set([...old, ...names])] : operation === 'clear' ? [] : old.filter(value => !names.includes(value))
      commonBaseline.value = await mutations.submit<SharedPolicy>('/api/settings/defaults', 'PATCH', { settings: { emoji_status_blocked_packs: updated }, baseline: commonBaseline.value }, undefined, '保存通用名单')
      form.emoji_status_blocked_packs = commonBaseline.value.settings.emoji_status_blocked_packs
      settingsBaseline.value.emoji_status_blocked_packs = [...form.emoji_status_blocked_packs]
      emojiPacksText.value = ''; await reloadGroups(); ElMessage.success('已保存通用名单'); return
    }
    const result = await mutations.submit<{ packs: string[]; added: string[]; removed: string[] }>(`/api/groups/${id}/emoji-status-packs`, 'POST', { operation, packs }, undefined, '修改状态表情名单')
    if (editingId.value === id) {
      form.emoji_status_blocked_packs = result.packs; settingsBaseline.value.emoji_status_blocked_packs = [...result.packs]
      if (operation === 'add') emojiPacksText.value = ''
    }
    const current = groups.value.find(row => String(row.id) === id)
    if (current) current.settings.emoji_status_blocked_packs = result.packs
    ElMessage.success(operation === 'add' ? result.added.length ? `已新增 ${result.added.length} 个，原名单已保留` : '已在名单中，无需重复添加' : operation === 'remove' ? '已移除' : '已清空名单')
  })
}
async function resetChat() {
  await safe(async () => { await mutations.submit(`/api/groups/${editingId.value}/chat/reset`, 'POST', {}, undefined, '重新开始群聊天'); ElMessage.success('已重新开始聊天；消息归档仍然保留') })
}
async function changeInheritance(key: keyof GroupSettings, restore: boolean) {
  if (!inheritance.value) return
  await safe(async () => {
    const result = await mutations.submit<Group>(`/api/groups/${editingId.value}/settings`, 'PATCH', {
      ...(restore ? { reset: [key] } : { settings: { [key]: form[key] } }), baseline: { [key]: settingsBaseline.value[key] },
      baseline_overrides: baselineOverrides.value,
    }, undefined, '修改设置继承来源')
    Object.assign(form, { [key]: result.settings[key] }); settingsBaseline.value[key] = result.settings[key] as never
    stagedReset.value = stagedReset.value.filter(item => item !== key)
    inheritance.value!.overrides = result.setting_overrides || []
    baselineOverrides.value = baselineOverrides.value.filter(item => item !== key)
    if (result.setting_overrides?.includes(key)) baselineOverrides.value.push(key)
    if (key === 'chat_sticker_packs') chatPacksText.value = form.chat_sticker_packs.join('\n')
    if (key === 'chat_antifraud_packs') antifraudPacksText.value = form.chat_antifraud_packs.join('\n')
    if (key === 'chat_ignored_texts') ignoredChatText.value = form.chat_ignored_texts.join('\n')
    if (key === 'chat_no_reply_user_ids') noReplyUsersText.value = form.chat_no_reply_user_ids.join('\n')
    if (key === 'chat_command_exceptions') commandExceptionsText.value = form.chat_command_exceptions.join('\n')
    if (key === 'telegram_allowed_links') allowedLinksText.value = form.telegram_allowed_links.join('\n')
    await reloadGroups(); ElMessage.success(restore ? '此项已恢复通用设置' : '此项已固定为本群设置')
  })
}
function restoreDefaults() {
  if (!inheritance.value) return
  resetValues.value = copySettings(inheritance.value.defaults)
  Object.assign(form, resetValues.value)
  stagedReset.value = Object.keys(form) as (keyof GroupSettings)[]
  emojiPacksText.value = ''; syncTextFields()
}
async function save() {
  const id = editingId.value
  if (await safe(async () => {
    if (emojiPacksText.value.trim()) throw new Error('请先点击“新增表情包”保存输入的链接，或清空新增输入框')
    const reset = pendingReset.value
    const changes = Object.fromEntries(Object.entries(draftSettings()).filter(([key, value]) => !reset.includes(key as keyof GroupSettings) && (stagedReset.value.includes(key as keyof GroupSettings) || JSON.stringify(value) !== JSON.stringify(settingsBaseline.value[key as keyof GroupSettings]))))
    const baseline = Object.fromEntries([...Object.keys(changes), ...reset].map(key => [key, settingsBaseline.value[key as keyof GroupSettings]]))
    if (sharedMode.value) await mutations.submit('/api/settings/defaults', 'PATCH', { settings: changes, baseline: commonBaseline.value }, undefined, '保存通用设置')
    else await mutations.submit(`/api/groups/${id}/settings`, 'PATCH', { settings: changes, baseline,
      baseline_overrides: baselineOverrides.value, ...(reset.length ? { reset } : {}) }, undefined, '保存群设置')
    await reloadGroups(); ElMessage.success('已保存'); emit('saved')
  })) { if (editingId.value === id) dialog.value = false }
}
</script>

<template>
<el-dialog v-model="dialog" :title="sharedMode ? '通用设置' : '群设置'" class="settings-dialog" width="min(760px, 94vw)" :before-close="requestClose" :close-on-click-modal="false" destroy-on-close>
<p v-if="sharedMode">修改会应用到没有单独设置该项目的群。</p>
<div class="settings-context"><p class="settings-group-name">{{ group?.title }}</p>
<el-dropdown trigger="click" @command="(value: string) => activeTab = value"><el-button text>更多设置</el-button><template #dropdown><el-dropdown-menu><el-dropdown-item v-for="tab in moreTabs" :key="tab.name" :command="tab.name">{{ tab.label }}</el-dropdown-item></el-dropdown-menu></template></el-dropdown>
</div>
<el-alert v-if="pendingReset.length" title="已将全部分页恢复为通用设置，保存后生效。随后改动的项目将作为本群设置。" type="info" :closable="false"/>
<el-tabs v-model="activeTab" class="settings-tabs">
<el-tab-pane v-for="tab in visibleTabs" :key="tab.name" :label="tab.label" :name="tab.name">
<template v-if="tab.name === 'inheritance' && activeTab === 'inheritance'">
<p v-if="sharedMode">通用设置是各群的继承来源；本群覆盖请在对应群中管理。</p>
<template v-else-if="inheritance">
<el-table class="inheritance-table" :data="inheritedRows" max-height="calc(100dvh - 350px)">
<el-table-column prop="label" label="设置" min-width="160" fixed="left"/>
<el-table-column label="当前值" min-width="160"><template #default="{ row }">{{ settingValue(row.key, form[row.key as keyof GroupSettings]) }}</template></el-table-column>
<el-table-column label="通用值" min-width="160"><template #default="{ row }">{{ settingValue(row.key, inheritance.defaults[row.key as keyof GroupSettings]) }}</template></el-table-column>
<el-table-column label="来源" width="130"><template #default="{ row }">{{ sourceLabel(row.key) }}</template></el-table-column>
<el-table-column label="操作" width="130" fixed="right"><template #default="{ row }"><el-button text :disabled="busy" @click="changeInheritance(row.key, inheritance!.overrides.includes(row.key))">{{ inheritance.overrides.includes(row.key) ? '恢复此项' : '固定为本群值' }}</el-button></template></el-table-column>
</el-table>
<div class="inheritance-cards">
<article v-for="row in inheritedRows" :key="row.key">
<strong>{{ row.label }}</strong><dl><div><dt>当前值</dt><dd>{{ settingValue(row.key, form[row.key]) }}</dd></div><div><dt>通用值</dt><dd>{{ settingValue(row.key, inheritance.defaults[row.key]) }}</dd></div></dl>
<div class="inheritance-card-actions"><span class="muted">{{ sourceLabel(row.key) }}</span><el-button :disabled="busy" @click="changeInheritance(row.key, inheritance!.overrides.includes(row.key))">{{ inheritance.overrides.includes(row.key) ? '恢复此项' : '固定为本群值' }}</el-button></div>
</article>
</div>
</template>
<p v-else>正在读取继承来源…</p>
</template>
<el-form v-if="activeTab === tab.name" label-position="top" class="settings-form" @submit.prevent="save">
<section v-show="activeTab === 'policy'" aria-label="审核与提醒设置">
<el-form-item :label="catalog!.settings.labels?.ai_ad_mute_notice"><el-switch v-model="form.ai_ad_mute_notice" :aria-label="catalog!.settings.labels?.ai_ad_mute_notice"/></el-form-item>
<div class="settings-grid"><el-form-item v-for="key in policyNumbers" :key="key" :label="catalog!.settings.labels?.[key] || key">
<el-input-number v-model="form[key]" :min="bounds(key).minimum" :max="bounds(key).maximum" :aria-label="catalog!.settings.labels?.[key] || key"/>
</el-form-item></div>
<el-form-item label="AI广告累计处理"><el-select v-model="form.ai_ad_penalty" aria-label="AI广告累计处理"><el-option v-for="(label, value) in settingOptions.ai_ad_penalty" :key="value" :value="value" :label="label"/></el-select></el-form-item>
<el-form-item label="频道身份广告处理"><el-select v-model="form.channel_ad_penalty" aria-label="频道身份广告处理"><el-option v-for="(label, value) in settingOptions.channel_ad_penalty" :key="value" :value="value" :label="label"/></el-select></el-form-item>
<el-form-item label="引用或转发外群、频道消息的处理"><el-select v-model="form.external_channel_penalty" aria-label="引用或转发外群、频道消息的处理"><el-option v-for="(label, value) in settingOptions.external_channel_penalty" :key="value" :value="value" :label="label"/></el-select></el-form-item>
<el-form-item label="新学习推广目标的处理"><el-select v-model="form.learned_target_penalty" aria-label="新学习推广目标的处理"><el-option v-for="(label, value) in settingOptions.learned_target_penalty" :key="value" :value="value" :label="label"/></el-select></el-form-item>
<el-form-item label="忽略纯数字独立开场"><el-switch v-model="form.chat_ignore_numeric_openings" aria-label="忽略纯数字独立开场"/></el-form-item>
<p class="muted">系统提醒包括处罚通知和发到群里的操作结果。账号冷却和重复聊天时长设为 0 可关闭对应限制；历史已过期的记录不会恢复。</p>
</section>
<section v-show="activeTab === 'verification'" aria-label="入群验证设置">
<el-form-item label="验证方式">
<el-select v-model="form.verification_method" aria-label="验证方式"><el-option v-for="(label, value) in settingOptions.verification_method" :key="value" :value="value" :label="label"/></el-select>
</el-form-item>
<el-form-item v-if="form.verification_method === 'channel'" label="订阅验证频道">
<el-input v-model="form.verification_channel" aria-label="订阅验证频道" placeholder="@频道用户名或 t.me 频道链接"/>
</el-form-item>
<p v-if="form.verification_method === 'channel'" class="muted">机器人须为频道管理员。已订阅者自动通过；其他成员订阅后自动放行，无需点击检查。</p>
<p v-else-if="form.verification_method === 'text'" class="muted">随机加减法题，点击四个选项中的正确答案。仅入群者本人可作答，无需发送文字。</p>
<el-form-item label="已入群成员验证失败处理">
<el-select v-model="form.verification_failure_action" aria-label="验证失败处理"><el-option v-for="(label, value) in settingOptions.verification_failure_action" :key="value" :value="value" :label="label"/></el-select>
</el-form-item>
<p class="muted">超时或错误次数用尽后执行所选方式；默认永久禁言，可由管理员放行或重出题。申请入群者尚未进群，失败仅拒绝申请。</p>
</section>
<EmergencyProtection v-if="activeTab === 'protection' && group && !sharedMode" :group-id="group.id"/>
<section v-if="['verification', 'moderation', 'archive', 'protection'].includes(activeTab)" :aria-label="activeTab === 'protection' ? '联合刷屏与应急设置' : activeTab === 'moderation' ? '防广告设置' : activeTab === 'archive' ? '消息归档设置' : '验证选项'">
<div class="settings-toggles">
<el-form-item v-for="[key, name] in boolSettings" :key="key" :label="name">
<el-switch v-model="form[key]" :aria-label="name"/>
</el-form-item>
</div>
<div class="settings-grid">
<el-form-item v-for="[key, name] in numericSettings" :key="key" :label="name">
<el-input-number v-model="form[key]" :min="bounds(key).minimum" :max="bounds(key).maximum"/>
</el-form-item>
</div>
</section>
<section v-show="activeTab === 'moderation'" aria-label="防广告处理说明">
<p class="muted" v-if="form.linked_channel_auto_unpin">关联频道的新同步消息会自动取消置顶，手动置顶仍保留。机器人须有置顶消息权限。</p>
<h3>防冒充</h3>
<el-form-item label="开启防冒充核验"><el-switch v-model="form.identity_enabled" aria-label="开启防冒充核验"/></el-form-item>
<div class="settings-grid">
<el-form-item label="本人的 Telegram 数字 ID"><el-input-number v-model="form.identity_user_id" :min="0" :max="4503599627370495" :controls="false" aria-label="本人的 Telegram 数字 ID"/></el-form-item>
<el-form-item label="受保护昵称"><el-input v-model="identityNamesText" type="textarea" :rows="2" aria-label="受保护昵称" placeholder="每行一个昵称"/></el-form-item>
<el-form-item label="确认冒充后的处理"><el-select v-model="form.identity_action" aria-label="确认冒充后的处理"><el-option v-for="(label, value) in settingOptions.identity_action" :key="value" :value="value" :label="label"/></el-select></el-form-item>
</div>
<div class="settings-toggles">
<el-form-item label="匹配昵称后的括号说明"><el-switch v-model="form.identity_parentheses"/></el-form-item>
<el-form-item label="比对头像"><el-switch v-model="form.identity_match_photo"/></el-form-item>
<el-form-item label="比对非空简介"><el-switch v-model="form.identity_match_bio"/></el-form-item>
</div>
<p class="muted">同名且头像或非空简介与本人相同，才按冒充处理。</p>
<details class="secondary-details"><summary>限制说明</summary>
<p>新成员发够指定条数的不同纯文字，或入群满 {{ form.media_newcomer_days }} 天，即解除图片及视频限制。</p>
<p>“只拦截广告联系人名片”关闭后，分享任何联系人都会删除消息并封禁。</p>
<p>观察期结束且发言条数达标后，解除新人限制。</p>
</details>
<el-form-item label="允许的 Telegram 链接">
<el-input v-model="allowedLinksText" type="textarea" :rows="3" placeholder="每行一个群组、频道或邀请链接"/>
</el-form-item>
</section>
<section v-show="activeTab === 'archive'" aria-label="归档说明"><p class="muted">保存机器人收到的群消息、编辑版本和处置结果。关闭记录不会清除已有数据；图片、视频原文件不会自动下载。已有消息可在“消息归档”中查询和导出。</p></section>
<section v-show="activeTab === 'emoji'" aria-label="状态表情设置">
<el-form-item label="名字旁状态表情包黑名单">
<div style="display:flex;flex-direction:column;gap:6px;width:100%">
<div v-for="pack in form.emoji_status_blocked_packs" :key="pack" style="display:flex;align-items:center;justify-content:space-between;gap:8px">
<span style="overflow-wrap:anywhere">{{ pack }}</span>
<el-button text type="danger" :disabled="busy" :aria-label="`移除 ${pack}`" @click="changeEmojiPacks('remove', pack)">移除</el-button>
</div>
<span v-if="!form.emoji_status_blocked_packs?.length" class="muted">当前名单为空</span>
</div>
</el-form-item>
<el-form-item label="新增状态表情包">
<el-input v-model="emojiPacksText" type="textarea" :rows="2" placeholder="只填写新链接或短名称，多个可以换行；原名单自动保留"/>
</el-form-item>
<div style="display:flex;gap:8px;flex-wrap:wrap">
<el-button :disabled="busy" @click="changeEmojiPacks('add')">新增表情包</el-button>
<el-button type="danger" plain :disabled="busy || !form.emoji_status_blocked_packs?.length" @click="changeEmojiPacks('clear')">清空状态表情包黑名单</el-button>
</div>
<p class="muted">新增、移除和清空会立即保存，不影响其他尚未保存的群设置；重复链接自动忽略。</p>
<p class="muted">入群命中会永久封禁，发言命中会删除消息并永久禁言。清空名单不会解除已有处罚。</p>
</section>
<section v-show="activeTab === 'chat'" aria-label="群聊天设置">
<div class="settings-grid"><el-form-item v-for="key in chatTimingNumbers" :key="key" :label="catalog!.settings.labels?.[key] || key">
<el-input-number v-model="form[key]" :min="bounds(key).minimum" :max="bounds(key).maximum" :aria-label="catalog!.settings.labels?.[key] || key"/>
</el-form-item></div>
<p v-if="!chatStatus.configured" class="muted">尚未配置聊天服务。</p>
<details v-if="chatStatus.configured" class="secondary-details"><summary>聊天用量</summary>
<p>模型：{{ chatStatus.model }}</p>
<p v-if="chatStatus.budget">今日请求 {{ chatStatus.budget.group_calls }}/{{ chatStatus.budget.group_call_limit }}；Token {{ chatStatus.budget.group_tokens }}/{{ chatStatus.budget.group_token_limit }}</p>
</details>
<el-alert v-if="chatStatus.error" :title="chatStatus.error" type="warning" :closable="false"/>
<div class="settings-toggles">
<el-form-item label="开启群聊天">
<el-switch v-model="form.chat_enabled" aria-label="开启群聊天"/>
</el-form-item>
<el-form-item label="主动参与讨论">
<el-switch v-model="form.chat_proactive" aria-label="主动参与讨论"/>
</el-form-item>
<el-form-item label="AI广告识别与累计处罚">
<el-switch v-model="form.chat_advertiser_cooldown" aria-label="AI广告识别与累计处罚"/>
</el-form-item>
</div>
<p class="muted">广告审核独立运行，不受聊天开关影响。</p>
<el-form-item label="聊天昵称">
<el-input v-model="form.chat_name" :minlength="bounds('chat_name').minLength" :maxlength="bounds('chat_name').maxLength" placeholder="群友也可以叫这个昵称来唤醒机器人"/>
</el-form-item>
<el-form-item label="性格与说话习惯">
<el-input v-model="form.chat_persona" type="textarea" :rows="3" :maxlength="bounds('chat_persona').maxLength" show-word-limit/>
</el-form-item>
<el-form-item label="聊天忽略口令">
<el-input v-model="ignoredChatText" type="textarea" :rows="3" placeholder="每行一条其他机器人的按钮文字，例如签到、积分、币圈教程"/>
</el-form-item>
<p class="muted">整条消息与口令相同时，不触发聊天。</p>
<el-form-item label="不回复名单">
<el-input v-model="noReplyUsersText" type="textarea" :rows="3" placeholder="用户数字 ID，每行一个"/>
</el-form-item>
<p class="muted">名单内成员不会收到聊天回复；广告审核照常。</p>
<el-form-item label="自动识别重复口令">
<el-switch v-model="form.chat_command_learning" aria-label="自动识别重复口令"/>
</el-form-item>
<el-form-item :label="`${form.chat_evidence_hours} 小时内识别次数（至少 ${form.chat_command_min_users} 位群友）`">
<el-input-number v-model="form.chat_command_threshold" :aria-label="catalog!.settings.labels?.chat_command_threshold" :min="bounds('chat_command_threshold').minimum" :max="bounds('chat_command_threshold').maximum"/>
</el-form-item>
<p class="muted">达到次数和人数后自动忽略口令，不删除群消息。</p>
<el-table v-if="chatStatus.commands?.items.length" :data="chatStatus.commands.items" size="small">
<el-table-column prop="text" label="口令"/>
<el-table-column prop="count" label="次数" width="65"/>
<el-table-column prop="users" label="人数" width="65"/>
<el-table-column label="状态" width="80"><template #default="{ row }">{{ row.ignored ? '已忽略' : '观察中' }}</template></el-table-column>
</el-table>
<el-form-item label="口令识别例外">
<el-input v-model="commandExceptionsText" type="textarea" :rows="2" placeholder="每行一条，恢复被自动识别的正常用语"/>
</el-form-item>
<div class="settings-grid">
<el-form-item label="最近上下文条数">
<el-input-number v-model="form.chat_history" :min="bounds('chat_history').minimum" :max="bounds('chat_history').maximum"/>
</el-form-item>
<el-form-item v-for="key in chatIntervals" :key="key" :label="catalog!.settings.labels?.[key] || key">
<el-input-number v-model="form[key]" :min="bounds(key).minimum" :max="bounds(key).maximum" :aria-label="catalog!.settings.labels?.[key] || key"/>
</el-form-item>
</div>
<div class="settings-toggles">
<el-form-item label="聊天使用贴纸">
<el-switch v-model="form.chat_stickers" aria-label="聊天使用贴纸"/>
</el-form-item>
<el-form-item label="偶尔发防诈贴纸">
<el-switch v-model="form.chat_antifraud" aria-label="偶尔发防诈贴纸"/>
</el-form-item>
</div>
<el-form-item label="聊天贴纸包">
<el-input v-model="chatPacksText" type="textarea" :rows="4" placeholder="每行一个 t.me/addstickers 链接或短名称；留空停用"/>
</el-form-item>
<el-form-item label="聊天贴纸最短间隔（秒）">
<el-input-number v-model="form.chat_sticker_interval" :min="bounds('chat_sticker_interval').minimum" :max="bounds('chat_sticker_interval').maximum"/>
</el-form-item>
<el-form-item label="防诈贴纸包">
<el-input v-model="antifraudPacksText" type="textarea" :rows="2" placeholder="每行一个 addstickers 链接或短名称；默认 FTX888"/>
</el-form-item>
<el-form-item label="防诈提醒最短间隔（秒）">
<el-input-number v-model="form.chat_antifraud_interval" :min="bounds('chat_antifraud_interval').minimum" :max="bounds('chat_antifraud_interval').maximum"/>
</el-form-item>
<details v-if="chatStatus.stickers" class="secondary-details"><summary>贴纸加载状态</summary>
<p>已加载 {{ chatStatus.stickers.ready }}/{{ chatStatus.stickers.total }} 个贴纸包<span v-if="chatStatus.stickers.unavailable?.length">；暂不可用：{{ chatStatus.stickers.unavailable.join('、') }}</span></p>
</details>
<el-alert v-if="chatStatus.stickers?.error" :title="chatStatus.stickers.error" type="warning" :closable="false"/>
<el-button v-if="!sharedMode" @click="resetChat">重新开始聊天上下文</el-button>
</section>
</el-form>
</el-tab-pane>
</el-tabs>
<el-alert v-if="error" :title="error" type="error" show-icon class="error-banner" @close="error = ''"/>
<template #footer>
<el-button v-if="!sharedMode" :disabled="busy || !inheritance" @click="restoreDefaults">全部恢复通用设置</el-button>
<span class="settings-save-note">保存会应用所有分页中的修改</span>
<el-button :disabled="busy" @click="requestClose">取消</el-button>
<el-button type="primary" :loading="busy" @click="save">保存</el-button>
</template>
</el-dialog>
</template>
