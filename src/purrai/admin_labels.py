"""Administrator labels and configuration field descriptions."""

STATE = {
    "migrated": "已升级为超级群",
    "unapproved": "等待所有者批准",
    "pending": "等待处理",
    "active": "保护中",
    "paused": "已暂停",
    "error": "需要处理",
    "muting": "正在禁言",
    "checking": "正在核实订阅",
    "releasing": "等待恢复发言",
    "removing": "正在移出",
    "failing": "正在执行失败处理",
    "passed": "已通过",
    "failed": "失败",
    "succeeded": "已完成",
    "reviewed": "已人工核实",
    "cancelled": "已取消",
    "left": "已退群",
    "superseded": "已换新验证",
}

CHAT_STATES = {
    "pending": "等待处理", "generating": "请求模型", "sending": "正在发送", "done": "已回复",
    "silent": "保持静默", "skipped": "已跳过", "merged": "合并处理", "failed": "失败",
    "retracting": "正在撤回", "retracted": "已撤回", "retraction_failed": "撤回失败",
}

BACKUP_FIELDS = {
    "enabled": "定时备份", "hour_beijing": "北京时间执行小时", "interval_days": "间隔天数",
    "retention_days": "保留天数", "retention_count": "最多保留份数", "max_total_mb": "备份总量上限（MB）",
    "prune_enabled": "允许自动整理自有备份", "exercise_after_backup": "备份后自动恢复演练",
}


OPERATIONS = {
    "channel_ad_ban": "封禁广告频道在本群发言",
    "channel_unban": "解除频道发言封禁",
    "linked_channel_unpin": "取消关联频道自动置顶",
    "identity_check": "防冒充资料核验",
    "auto_reply": "关键词自动回复",
    "points_message": "积分互动",
    "lottery_notice": "抽奖公告与结果",
    "lottery_manage": "抽奖管理",
    "points_policy": "修改积分设置",
    "group_menu": "更新或清除底部菜单",
    "group_menu_settings": "底部菜单设置",
    "auto_reply_rule": "修改自动回复规则",
    "group_migration": "群升级数据接续",
    "emergency": "临时应急保护",
    "release": "放行",
    "reissue": "重新出题",
    "subscription_check": "自动核实频道订阅",
    "ban": "临时封禁",
    "mute": "临时禁言",
    "unmute": "解除 PurrAI 禁言",
    "unban": "解除 PurrAI 封禁或禁言",
    "revoke_warning": "撤销警告",
    "violation_correction": "误判纠正",
    "delivery_review": "人工核实发送结果",
    "owner_alert": "运行异常通知",
    "archive_quota": "修改归档额度",
    "archive_purge": "整理已导出归档",
    "backup_plan": "设置备份计划",
    "backup_exercise": "备份恢复演练",
    "backup_retention": "整理自有备份",
    "manual_mute": "手动禁言",
    "manual_ban": "手动封禁",
    "challenge": "重新出题",
    "settings": "修改配置",
    "rule": "修改规则",
    "whitelist": "白名单",
    "member_permissions": "Telegram 成员权限变化",
    "activate": "启用保护",
    "verify_mute": "验证禁言",
    "moderation_mute": "违规禁言",
    "delete": "删除消息",
    "warn": "群内通知",
    "progress": "更新验证输入",
    "batch_release": "批量放行",
    "admin_notify": "执行结果回执",
    "admin": "管理员授权",
    "backup": "生成备份",
    "retry": "重试任务",
    "retry_event": "重试事件",
    "profile_mute": "昵称或简介命中永久禁言",
    "emoji_status_check": "检查名字旁状态表情",
    "emoji_status_mute": "状态表情命中永久禁言",
    "contact_kick": "分享联系人踢出群聊",
    "contact_ban": "分享联系人永久封禁",
    "emoji_status_ban": "状态表情命中永久封禁",
    "advertisement_check": "核实 Telegram 外群链接",
    "advertisement_ban": "广告或外群引流永久封禁",
    "rule_mute": "正文广告规则永久禁言",
    "spam_mute": "重复刷屏临时禁言",
    "ai_ad_mute": "AI广告永久禁言",
    "join_link": "生成申请入群链接",
    "verification_failure": "验证失败处理",
    "archive_export": "导出消息归档",
}


FAILURE_ACTIONS = {
    "decline_uncertain": "拒绝申请结果未确认，请核实 Telegram 中的结果",
    "decline_failed": "拒绝申请未完成，请核实申请与机器人权限",
    "permanent_mute": "永久禁言，留在群里",
    "permanent_ban": "已踢出并禁止重新加入",
    "kick": "已踢出，可重新加入",
    "decline": "拒绝入群申请",
    "legacy_ban": "旧版或手动临时封禁",
}


BOOLEANS = {
    "linked_channel_auto_unpin": "取消关联频道自动置顶",
    "admin_submission_notice": "在群内显示管理操作提交提示",
    "bio_advertising_enabled": "检查用户简介广告",
    "coordinated_enabled": "多账号重复刷屏检测",
    "raid_enabled": "集中入群时自动应急保护",
    "archive_enabled": "记录群消息归档",
    "join_requests": "申请入群先验证",
    "verification_enabled": "入群验证",
    "newcomer_links": "新成员限制链接",
    "newcomer_mentions": "新成员限制 @账号及群组",
    "newcomer_forwards": "新成员限制用户及频道转发",
    "newcomer_wallets": "全员拦截钱包及代币合约地址",
    "repeat_enabled": "重复刷屏检测",
    "block_invites": "群邀请链接拦截",
    "similar_enabled": "近似内容刷屏检测",
    "burst_enabled": "连续发送检测",
    "advertising_ban": "明确广告招揽永久封禁",
    "inline_buttons_ban": "带按钮消息删除并永久封禁",
    "contact_ads_only": "只拦截广告联系人名片",
    "external_group_ban": "拦截外群链接及来自外群、频道的引用和转发",
    "external_invite_ban": "外部私密邀请统一封禁",
}


NUMBERS = {
    "bio_cache_seconds": "用户简介刷新间隔（秒）",
    "coordinated_window": "多账号刷屏统计窗口（秒）",
    "coordinated_count": "相同内容的不同账号数",
    "coordinated_min_length": "多账号刷屏最短内容长度",
    "raid_window": "集中入群统计窗口（秒）",
    "raid_count": "触发应急的不同入群账号数",
    "emergency_seconds": "临时应急保护持续时间（秒）",
    "verification_timeout": "验证时限（秒）",
    "max_attempts": "最多错误次数",
    "failure_ban_seconds": "手动封禁及申请重试间隔（秒）",
    "newcomer_seconds": "新成员限制期（秒）",
    "newcomer_messages": "通过观察期所需不同有效纯文字条数（0 关闭）",
    "media_min_text_messages": "发图及表情前独立文字条数（0 关闭）",
    "repeat_window": "重复检测窗口（秒）",
    "repeat_count": "重复消息触发条数",
    "similar_window": "近似内容窗口（秒）",
    "similar_count": "近似内容触发条数",
    "similar_threshold": "近似程度（百分比）",
    "similar_min_length": "近似检测最短长度",
    "burst_window": "连续发送窗口（秒）",
    "burst_count": "连续发送触发条数",
    "mute_seconds": "手动禁言（秒）",
}


KINDS = {
    "keyword": "关键词",
    "block_domain": "禁止域名",
    "allow_domain": "允许域名",
    "block_mention": "禁止引流账号",
    "allow_mention": "允许提及账号",
    "block_target": "推广目标黑名单",
    "block_emoji_pack": "消息表情包黑名单",
}


MODES = {"contains": "包含", "exact": "完整", "compact": "忽略表情和分隔符", "pinyin": "谐音"}


SCOPES = {
    "bio": "用户简介",
    "message": "正文",
    "name": "昵称及用户名",
    "either": "昵称或正文",
    "name_and_message": "昵称＋正文组合",
}


CHAT_FIELDS = {
    "chat_name": "聊天昵称",
    "chat_persona": "性格与说话习惯",
    "chat_ignored_texts": "聊天忽略口令（每行一条，完整匹配，- 清空）",
    "chat_no_reply_user_ids": "不回复名单（用户数字 ID，每行一个，- 清空）",
    "chat_command_threshold": "口令识别次数",
    "chat_command_exceptions": "口令识别例外（每行一条，- 清空）",
    "chat_history": "最近消息条数",
    "chat_interval": "主动接话检查间隔（秒）",
    "chat_sticker_packs": "聊天贴纸包（addstickers 链接或短名称，多个用空格或换行分隔，- 清空）",
    "chat_sticker_interval": "聊天贴纸最短间隔（秒）",
    "chat_antifraud_packs": "防诈贴纸包（addstickers 链接或短名称，多个用空格或换行分隔，- 清空）",
    "chat_antifraud_interval": "防诈提醒最短间隔（秒）",
}


CHAT_BUTTON_LABELS = {
    "chat_name": "聊天昵称",
    "chat_persona": "性格与说话习惯",
    "chat_ignored_texts": "聊天忽略口令",
    "chat_no_reply_user_ids": "不回复名单",
    "chat_command_threshold": "口令识别次数",
    "chat_command_exceptions": "口令识别例外",
    "chat_history": "最近消息条数",
    "chat_interval": "主动接话检查间隔",
    "chat_sticker_packs": "聊天贴纸包",
    "chat_sticker_interval": "聊天贴纸最短间隔",
    "chat_antifraud_packs": "防诈贴纸包",
    "chat_antifraud_interval": "防诈提醒最短间隔",
}


NAVIGATION_ACTIONS = {
    "lottery_home", "lottery_detail", "lottery_new", "lottery_field", "lottery_confirm",
    "ops_chat", "ops_emergency", "ops_emergency_prompt", "ops_backups", "ops_backup_prompt",
    "batch_review", "batch_page", "batch_reason",
    "member_detail",
    "review_search", "review_search_prompt", "review_correction", "review_show", "review_reason",
    "policy_home", "policy_settings", "policy_field", "policy_rules", "policy_rule",
    "policy_new_rule", "policy_prompt", "policy_inheritance",
    "group_admission",
    "groups",
    "group",
    "access_panel",
    "settings",
    "archive",
    "archive_detail",
    "list",
    "detail",
    "members",
    "emoji_packs",
    "admins",
    "system",
    "failures",
    "prompt",
    "confirm",
    "emoji_packs_clear_confirm",
    "permissions",
}
