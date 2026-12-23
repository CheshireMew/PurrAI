from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator
from purrai.pack_names import DEFAULT_BLOCKED_PACKS, emoji_pack_name as pack_name
from purrai.pack_names import DEFAULT_ANTIFRAUD_PACKS, DEFAULT_CHAT_PACKS, sticker_pack_name
from purrai.installation_defaults import initial_list
from purrai.telegram_links import channel_username


class GroupSettings(BaseModel):
    bio_advertising_enabled: bool = Field(default=True, title="检查用户简介广告")
    bio_cache_seconds: int = Field(default=300, ge=30, le=3600, title="用户简介刷新间隔（秒）")
    notice_seconds: int = Field(default=30, ge=5, le=3600, title="群内系统提醒保留秒数")
    admin_submission_notice: bool = Field(default=False, title="在群内显示管理操作提交提示")
    linked_channel_auto_unpin: bool = Field(default=False, title="取消关联频道自动置顶")
    ai_ad_mute_notice: bool = Field(default=False, title="在群内发送 AI 广告禁言通知")
    ai_ad_window_hours: int = Field(default=72, ge=1, le=720, title="AI广告累计窗口（小时）")
    ai_ad_limit: int = Field(default=3, ge=1, le=100, title="AI广告累计次数")
    ai_ad_penalty: Literal["delete", "permanent_mute"] = Field(default="permanent_mute", title="AI广告累计处理")
    channel_ad_penalty: Literal["delete", "ban"] = Field(default="ban", title="频道身份广告处理")
    external_channel_penalty: Literal["delete", "permanent_mute", "ban"] = Field(default="ban", title="引用或转发外群、频道消息的处理")
    spam_mute_seconds: int = Field(default=1800, ge=30, le=2592000, title="刷屏禁言秒数")
    media_newcomer_days: int = Field(default=15, ge=0, le=365, title="发图门槛适用天数")
    learned_target_penalty: Literal["delete", "permanent_mute", "ban"] = Field(default="ban", title="新学习推广目标的处理")
    chat_advertiser_cooldown_seconds: int = Field(default=1800, ge=0, le=604800, title="广告账号聊天冷却秒数")
    chat_evidence_hours: int = Field(default=168, ge=1, le=720, title="口令及广告记忆时长（小时）")
    chat_command_min_users: int = Field(default=3, ge=1, le=100, title="学习口令所需人数")
    chat_min_opening_chars: int = Field(default=4, ge=0, le=100, title="独立开场最少字数")
    chat_ignore_numeric_openings: bool = Field(default=True, title="忽略纯数字独立开场")
    chat_repeat_hours: int = Field(default=24, ge=0, le=720, title="相同聊天内容忽略时长（小时）")
    identity_enabled: bool = Field(default=False, title="防冒充核验")
    identity_user_id: int = Field(default=0, ge=0, le=2**52 - 1, strict=True, title="本人 Telegram ID")
    identity_names: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(default_factory=list, max_length=20, title="受保护昵称")
    identity_parentheses: bool = Field(default=True, title="匹配昵称后的括号说明")
    identity_match_bio: bool = Field(default=True, title="比对非空简介")
    identity_match_photo: bool = Field(default=True, title="比对头像")
    identity_action: Literal["kick", "ban"] = Field(default="kick", title="确认冒充后的处理")

    @field_validator("identity_names")
    @classmethod
    def clean_identity_names(cls, values):
        return list(dict.fromkeys(v.strip() for v in values if v.strip()))

    @model_validator(mode="after")
    def valid_identity_protection(self, info: ValidationInfo):
        if info.context and info.context.get("partial"):
            return self
        if self.identity_enabled and (not self.identity_user_id or not self.identity_names
                                     or not (self.identity_match_bio or self.identity_match_photo)):
            raise ValueError("防冒充需要本人的数字 ID、受保护昵称，及至少一种资料比对方式")
        return self

    chat_message_max_age_seconds: int = Field(default=120, ge=1, le=86400, title="聊天消息处理时限（秒）")
    chat_context_hours: int = Field(default=6, ge=1, le=48, title="聊天上下文保留时长（小时）")
    chat_dialogue_seconds: int = Field(default=120, ge=0, le=86400, title="连续对话窗口（秒）")
    chat_burst_seconds: int = Field(default=10, ge=0, le=300, title="连续消息合并窗口（秒）")
    chat_enabled: bool = False
    chat_proactive: bool = True
    chat_advertiser_cooldown: bool = True
    chat_name: str = Field(default="柴郡喵", min_length=2, max_length=24)
    chat_persona: str = Field(
        default="随性、好奇，有一点幽默，跟群友相处熟络，用自然随意的群聊口吻说话。",
        max_length=1000,
    )
    chat_ignored_texts: list[str] = Field(
        default_factory=lambda: initial_list("chat_ignored_texts"),
        max_length=100,
    )
    chat_no_reply_user_ids: list[Annotated[int, Field(strict=True, gt=0, le=2**52 - 1)]] = Field(
        default_factory=list, max_length=500,
    )

    @field_validator("chat_no_reply_user_ids")
    @classmethod
    def unique_no_reply_users(cls, values):
        return list(dict.fromkeys(values))

    chat_command_learning: bool = True
    chat_command_threshold: int = Field(default=5, ge=3, le=50)
    chat_command_exceptions: list[str] = Field(default_factory=list, max_length=100)
    chat_history: int = Field(default=40, ge=10, le=80)
    chat_interval: int = Field(default=30, ge=15, le=3600)
    chat_followup_interval: int = Field(default=8, ge=1, le=3600, title="续聊检查间隔（秒）")
    chat_silent_interval: int = Field(default=10, ge=1, le=3600, title="无需回复后再检查（秒）")
    chat_stickers: bool = True
    chat_sticker_packs: list[str] = Field(default_factory=lambda: list(DEFAULT_CHAT_PACKS), max_length=50)
    chat_sticker_interval: int = Field(default=60, ge=15, le=86400)
    chat_antifraud: bool = True
    chat_antifraud_packs: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ANTIFRAUD_PACKS), max_length=20
    )
    chat_antifraud_interval: int = Field(default=21600, ge=3600, le=604800)
    archive_enabled: bool = True
    join_requests: bool = False
    verification_enabled: bool = True
    verification_method: Literal["image", "text", "channel"] = "image"
    verification_channel: str = Field(default="", max_length=128)
    verification_timeout: int = Field(default=180, ge=30, le=3600)
    max_attempts: int = Field(default=3, ge=1, le=10)
    verification_failure_action: Literal["kick", "permanent_mute"] = "permanent_mute"

    @field_validator("verification_channel")
    @classmethod
    def normalize_verification_channel(cls, value):
        return channel_username(value)
    # Legacy key retained for explicit manual bans and join-request retry intervals.
    failure_ban_seconds: int = Field(default=600, ge=30, le=86400)
    newcomer_seconds: int = Field(default=259200, ge=0, le=259200)
    newcomer_links: bool = True
    newcomer_contacts: bool = True  # Legacy setting; contact sharing now always bans ordinary members.
    newcomer_messages: int = Field(default=3, ge=0, le=100)
    media_min_text_messages: int = Field(default=3, ge=0, le=100)
    emoji_status_blocked_packs: list[str] = Field(
        default_factory=lambda: list(DEFAULT_BLOCKED_PACKS), max_length=100
    )
    newcomer_mentions: bool = True
    newcomer_forwards: bool = True
    # Historical key retained for existing group settings and API clients.
    # Address blocking applies to every ordinary member, independent of tenure.
    newcomer_wallets: bool = True
    repeat_enabled: bool = True
    repeat_window: int = Field(default=30, ge=5, le=3600)
    repeat_count: int = Field(default=3, ge=2, le=100)
    slow_repeat_enabled: bool = True
    slow_repeat_window: int = Field(default=2400, ge=60, le=3600)
    slow_repeat_count: int = Field(default=3, ge=3, le=100)
    slow_repeat_min_interval: int = Field(default=60, ge=1, le=1800)
    slow_repeat_min_percent: int = Field(default=80, ge=1, le=100)

    @model_validator(mode="after")
    def valid_slow_repeat(self, info: ValidationInfo):
        if info.context and info.context.get("partial"):
            return self
        if self.slow_repeat_enabled and (self.slow_repeat_count - 1) * self.slow_repeat_min_interval > self.slow_repeat_window:
            raise ValueError("慢速重复检测窗口太短，请增加窗口时长或降低触发条数、最短间隔")
        return self

    similar_enabled: bool = True
    similar_window: int = Field(default=60, ge=5, le=3600)
    similar_count: int = Field(default=3, ge=2, le=100)
    similar_threshold: int = Field(default=85, ge=70, le=100)
    similar_min_length: int = Field(default=12, ge=8, le=200)
    burst_enabled: bool = True
    burst_window: int = Field(default=10, ge=2, le=300)
    burst_count: int = Field(default=4, ge=3, le=100)
    coordinated_enabled: bool = False
    coordinated_window: int = Field(default=60, ge=5, le=3600)
    coordinated_count: int = Field(default=4, ge=2, le=100)
    coordinated_min_length: int = Field(default=12, ge=8, le=200)
    raid_enabled: bool = False
    raid_window: int = Field(default=60, ge=5, le=3600)
    raid_count: int = Field(default=10, ge=3, le=1000)
    emergency_seconds: int = Field(default=1800, ge=60, le=86400)
    warning_window: int = Field(default=86400, ge=60, le=604800)
    warning_limit: int = Field(default=3, ge=1, le=100)
    mute_seconds: int = Field(default=259200, ge=30, le=2592000)
    block_invites: bool = False
    advertising_ban: bool = True
    inline_buttons_ban: bool = False
    contact_ads_only: bool = False
    external_group_ban: bool = True
    external_invite_ban: bool = True
    telegram_allowed_links: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("telegram_allowed_links")
    @classmethod
    def normalize_allowed_links(cls, values):
        from purrai.telegram_links import parse_link

        links = {}
        for value in values:
            link = parse_link(value.strip())
            if not link:
                raise ValueError("允许链接请填写 Telegram 群组、频道或邀请链接")
            links.setdefault(link.key, value.strip())
        return list(links.values())

    @field_validator("chat_name")
    @classmethod
    def chat_name_not_blank(cls, value):
        value = value.strip()
        if len(value) < 2 or "\n" in value:
            raise ValueError("聊天昵称请填写 2 至 24 个字符，不能换行")
        return value

    @field_validator("chat_ignored_texts", "chat_command_exceptions")
    @classmethod
    def normalize_chat_ignored_texts(cls, value):
        phrases = {}
        for item in value:
            item = item.strip()
            if not item:
                continue
            if len(item) > 80 or "\n" in item or "\r" in item:
                raise ValueError("聊天忽略口令每条最多 80 个字符，不能换行")
            phrases.setdefault("".join(item.split()).casefold(), item)
        return list(phrases.values())

    @field_validator("emoji_status_blocked_packs")
    @classmethod
    def normalize_emoji_packs(cls, value):
        return list(dict.fromkeys(pack_name(item) for item in value))

    @field_validator("chat_sticker_packs", "chat_antifraud_packs")
    @classmethod
    def normalize_sticker_packs(cls, value):
        names = {}
        for item in value:
            name = sticker_pack_name(item)
            names.setdefault(name.lower(), name)
        return list(names.values())


class EmergencyInput(BaseModel):
    request_id: str = Field(min_length=8, max_length=80)
    active: bool
    reason: str = Field(min_length=1, max_length=300)


class SettingsPatch(BaseModel):
    request_id: str = Field(default="", max_length=80)
    enabled: bool | None = None
    settings: dict | None = None
    baseline: dict | None = None
    baseline_overrides: list[str] | None = None
    reset: list[str] = Field(default_factory=list)

    @field_validator("reset")
    @classmethod
    def validate_reset(cls, value):
        if set(value) - GroupSettings.model_fields.keys():
            raise ValueError("恢复设置包含未知配置项")
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def reset_without_write(self):
        if set(self.reset) & (self.settings or {}).keys():
            raise ValueError("同一配置项不能同时修改和恢复")
        return self

    @field_validator("settings", "baseline")
    @classmethod
    def validate_changes(cls, value):
        if value is None:
            return None
        unknown = set(value) - GroupSettings.model_fields.keys()
        if unknown:
            raise ValueError("未知群设置：" + "、".join(sorted(unknown)))
        return GroupSettings.model_validate(value, context={"partial": True}).model_dump(include=set(value))


class EmojiPackChange(BaseModel):
    operation: Literal["add", "remove", "clear"] = "add"
    packs: list[str] = Field(default_factory=list, max_length=100)
    request_id: str = Field(min_length=8, max_length=80)

    @field_validator("packs")
    @classmethod
    def normalize_packs(cls, value):
        return list(dict.fromkeys(pack_name(item) for item in value))

    @model_validator(mode="after")
    def require_target(self):
        if self.operation != "clear" and not self.packs:
            raise ValueError("请填写要新增或移除的表情包链接")
        if self.operation == "clear" and self.packs:
            raise ValueError("清空名单不需要填写表情包")
        return self


class GroupAdmissionInput(BaseModel):
    group_id: int = Field(ge=-(2**63), le=-1)


class GroupAccessInput(BaseModel):
    approved: bool


class RuleInput(BaseModel):
    kind: Literal["keyword", "block_domain", "allow_domain", "block_mention", "allow_mention", "block_target", "block_emoji_pack"]
    value: str = Field(min_length=1, max_length=250)
    mode: Literal["contains", "exact", "compact", "pinyin"] = "contains"
    scope: Literal["message", "name", "bio", "either", "name_and_message"] = "message"
    context_value: str = Field(default="", max_length=250)
    meaning: str = Field(default="", max_length=1000)
    penalty: Literal["delete", "permanent_mute", "ai_confirmed_mute", "ban"] = "delete"
    name_penalty: Literal["delete", "permanent_mute", "ban"] = "permanent_mute"
    enabled: bool = True

    @field_validator("value")
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError("规则不能为空")
        return value.strip()

    @model_validator(mode="after")
    def safe_matching(self):
        if self.kind == "block_emoji_pack":
            self.value = pack_name(self.value)
            if self.scope != "message":
                raise ValueError("消息表情包规则仅检查实际发送内容；状态表情请使用独立黑名单")
            self.mode = "exact"
        if self.penalty == "ai_confirmed_mute" and (self.kind != "keyword" or self.scope == "name_and_message"):
            raise ValueError("AI确认后处罚仅用于独立关键词，不使用昵称与正文组合")
        if self.kind == "keyword":
            if self.scope == "name_and_message" and not self.context_value.strip():
                raise ValueError("组合规则需要同时填写昵称关键词和正文关键词")
            if self.mode == "pinyin":
                if len(self.value.strip()) < 2 or (
                    self.scope == "name_and_message" and len(self.context_value.strip()) < 2
                ):
                    raise ValueError("谐音规则请至少填写两个字的词组")
        return self


class SharedRuleInput(RuleInput):
    id: str = Field(default="", max_length=32)


class SharedPolicyPatch(BaseModel):
    settings: dict | None = None
    rules: list[SharedRuleInput] | None = Field(default=None, max_length=10000)
    baseline: dict | None = None
    request_id: str = Field(min_length=8, max_length=80)

    @field_validator("settings")
    @classmethod
    def validate_settings(cls, value):
        return SettingsPatch(settings=value).settings


class PreviewInput(BaseModel):
    text: str = Field(max_length=10000)
    sender_bio: str = Field(default="", max_length=4096)
    message_emoji_packs: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("message_emoji_packs")
    @classmethod
    def normalize_message_emoji_packs(cls, value):
        return list(dict.fromkeys(pack_name(item) for item in value))

    inline_buttons: bool = False
    newcomer: bool = False
    contact: bool = False
    contact_name: str = Field(default="", max_length=250)
    forwarded: bool = False
    repeats: int = Field(default=0, ge=0)
    similar: int = Field(default=0, ge=0)
    burst: int = Field(default=0, ge=0)
    sender_name: str = Field(default="", max_length=500)
    rules: list[RuleInput] | None = None
    draft: SharedRuleInput | None = None


class RuleBatchInput(BaseModel):
    request_id: str = Field(min_length=8, max_length=80)
    versions: dict[str, str] = Field(min_length=1, max_length=100)
    enabled: bool
    scope: Literal["local", "global"] = "local"


class WhitelistInput(BaseModel):
    user_id: int = Field(gt=0)
    verification: bool = True
    moderation: bool = True
    note: str = Field(default="", max_length=300)


class AdminInput(BaseModel):
    id: int = Field(gt=0)
    name: str = Field(default="", max_length=100)
    active: bool = True
    group_ids: list[int] = Field(default_factory=list)


class ActionInput(BaseModel):
    action: Literal[
        "release",
        "reissue",
        "mute",
        "ban",
        "unmute",
        "unban",
        "revoke_warning",
    ]
    reason: str = Field(min_length=1, max_length=300)
    request_id: str = Field(min_length=8, max_length=80)
    duration_seconds: int | None = Field(default=None, ge=30, le=2592000)

    @model_validator(mode="after")
    def duration_for_penalty(self):
        if self.duration_seconds is not None and self.action not in ("mute", "ban"):
            raise ValueError("只有禁言或封禁可以设置本次时长")
        return self


class ViolationCorrectionInput(BaseModel):
    request_id: str = Field(min_length=8, max_length=80)
    reason: str = Field(min_length=1, max_length=300)
    action: Literal["", "unmute", "unban"] = ""
    scope: Literal["local", "global"] = "local"
    rule_versions: dict[str, str] = Field(default_factory=dict, max_length=100)

    @field_validator("reason")
    @classmethod
    def meaningful_reason(cls, value):
        if not value.strip():
            raise ValueError("请填写纠正原因")
        return value.strip()


class ReleaseSelectionInput(BaseModel):
    state: str = Field(default="", max_length=40)
    verification_ids: list[str] | None = Field(default=None, min_length=1, max_length=1000)
    user_id: int | None = Field(default=None, gt=0)
    after: float = Field(default=0, ge=0)
    before: float = Field(default=0, ge=0)


class ReleasePendingInput(ActionInput):
    verification_ids: list[str] | None = Field(default=None, min_length=1, max_length=1000)
    snapshot: str = Field(default="", max_length=64)


class DeliveryResolutionInput(BaseModel):
    request_id: str = Field(min_length=8, max_length=80)
    outcome: Literal["completed", "not_completed"]
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("reason")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("请填写实际核实情况")
        return value.strip()


class ArchiveFilter(BaseModel):
    query: str = Field(default="", max_length=250)
    sender_id: int | None = None
    after: float = Field(default=0, ge=0)
    before: float = Field(default=0, ge=0)
    message_type: str = Field(default="", max_length=40)
    flagged: bool = False
    deletion: Literal["", "deleted", "already_absent", "pending", "failed", "not_requested"] = ""

    @model_validator(mode="after")
    def ordered_dates(self):
        if self.before and self.after > self.before:
            raise ValueError("开始时间不能晚于结束时间")
        return self


class ArchiveQuery(ArchiveFilter):
    page_number: int = Field(default=1, ge=1)
    size: int = Field(default=20, ge=1, le=100)


class ArchiveQuotaInput(BaseModel):
    request_id: str = Field(min_length=8, max_length=80)
    group_mb: int | None = Field(default=None, ge=1, le=1048576)
    global_mb: int | None = Field(default=None, ge=16, le=1048576)


class ArchivePurgeInput(BaseModel):
    request_id: str = Field(min_length=8, max_length=80)
    export_id: str = Field(min_length=16, max_length=64)
    confirm_count: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=300)


class BackupPlanInput(BaseModel):
    request_id: str = Field(min_length=8, max_length=80)
    version: str = Field(default="missing", min_length=1, max_length=80, exclude=True)
    enabled: bool = False
    hour_beijing: int = Field(default=3, ge=0, le=23)
    interval_days: int = Field(default=1, ge=1, le=30)
    retention_days: int = Field(default=30, ge=1, le=3650)
    retention_count: int = Field(default=10, ge=1, le=1000)
    max_total_mb: int = Field(default=2048, ge=16, le=1048576)
    prune_enabled: bool = False
    exercise_after_backup: bool = True


class BackupExerciseInput(BaseModel):
    request_id: str = Field(min_length=8, max_length=80)
    file: str = Field(min_length=1, max_length=150)


class ArchivePreviewInput(BaseModel):
    archive_ids: list[str] = Field(min_length=1, max_length=100)
    draft: SharedRuleInput | None = None
    newcomer: bool = False
