# 项目交接说明（给在本地继续工作的 Claude 看）

这个文件会被本地的 Claude Code 自动读取。前面的工作是在云端会话里做的，这里记录了需求、已做的事、踩过的坑和下一步。

## 用户与协作方式
- 用户不是程序员，用中文交流。需要**一步一步、能直接照做**的指导（点哪里、粘贴什么），不要只给概念。
- **2026-12-01 起转到本地开发**：程序目录就是本仓库 `D:\AI工作区\github\wechatbot-work`（git 仓库，`bennyzhou88/wechatbot-work`，`main` 分支）。用户直接在这里双击 `启动.bat` 运行机器人（v2026.12.4.11 前是 Run.exe）。旧的 `D:\AI工作区\WechatBot\...` 目录在这台电脑上不存在。
- 旧仓库 `bennyzhou88/wechatbot-new` 的 `claude/intelligent-darwin-x6npz4` 分支已不再使用。
- **没有一键更新了**（2026-12-02 用户要求删除 `一键更新.bat` 和 `tools/update.py`）。改完代码直接提交、推送到 GitHub；代码靠 Syncthing 同步到运行机器人的电脑，用户重启机器人即生效（见「运行环境」）。
- ⚠️ `config.py` 被 git 跟踪，用户会在里面填 API Key 和微信名单。**绝不要 `git add config.py` / `git commit -a`**，提交时只添加具体改动的文件。
- 根目录 `__init__.py` 被导入时会运行 `启动.bat`；已加判断，pytest 下不启动（否则测试会卡住，还会真的拉起配置页和 bot.py）。

## 业务需求（用户原话整理）
1. **客服前台**：客户不固定，经常有新客户加好友。客户发消息时，机器人只回"在的/请稍等"这类话，避免没人回；**具体业务一律由真人答复**。
2. 客户常把一句话拆成几段发，所以要等客户打完再处理。回复不要太快，加一个不太长的随机延迟。
3. **值班同事**（也就是"领导"，一位上级同事）负责真正答复客户。客户消息通过这个微信转给他，他回复后由机器人转给客户。
4. **领导交代任务**：
   - 把对话形式的订单汇总成 Excel，再回给领导。模板每次可能不同：领导会发模板文件，或者说"用上次那个模板"。
   - 把说过的事整理成日程，分享给参与者。
5. 公司用 **WPS 个人账号**，桌面版里的日历没有开放接口，但**支持导入 iCal（.ics）文件**。
6. 用户的思路：先搭框架，然后陪跑具体业务，逐步把各个技能（skill）完善起来。

## 已完成的工作（都在 `assistant/` 目录，bot.py 只通过钩子接入）
- `assistant/integration.py`：bot.py 与框架之间的胶水层。`ASSISTANT_ENABLE = False` 时所有钩子直接放行，行为与原版完全一致。
- `roles.py`：判断会话身份（leader / customer / other）。值班同事名单里的人另算 RELAYER，只认「#编号」开头的答复。
- `customer.py`：客服前台。
  - 新好友发招呼语；冷却期内只应答一次。
  - 每批客户消息带**固定编号**转给值班同事，格式 `【#3 客户：张三】`。
  - 同事回「#3 内容」或引用那条转发回复，机器人把内容原样转给客户（`relay()`）。
  - 真人接手后，机器人停止发应答语，但客户的后续消息照样转给同事。
- `discovery.py`：每 15 秒读一次会话列表（纯读库），发现新的私聊就接入客服。第一次扫描只记录基线，不处理。
- `humanize.py`：回复前随机延迟 3～10 秒，再按字数加最多 8 秒打字时间。
- `agent.py`：领导任务智能体，用 OpenAI 兼容接口的 tool calling。
  - 内置工具：回复领导、给领导发文件、读聊天记录、通知本人、发给第三方。发给第三方的消息会先登记，**必须等领导下一条消息确认后才执行**，这一条在代码里强制。
  - 只能访问 `workspace/` 和领导发来的附件。
- `skills/`：技能库，每个技能一个目录，`SKILL.md` 写流程，可选 `tools.py` 写工具。
  - `excel_template`：模板库、表头识别、按模板填表。
  - `calendar_event`：生成 .ics 文件和文字摘要。
- `wxbot.py`：给 `WxMessage` 新增 `file_name()` / `local_file_path()`，用来在本地找到领导发来的文件。
- 配置页 `templates/config_editor.html` + `config_editor.py`：新增左侧菜单「**值班同事**」。
  - 下拉单选，名单可增删并保存到 `DUTY_COLLEAGUE_OPTIONS`。
  - 走 `/duty_colleague` 接口，**选完立即生效**，机器人运行中也能切换。
- `bot.py` 的 `get_dynamic_config`：同一个键写了多次时取**最后一次**（以前取第一次）；容忍行尾 `# 注释`。
- 测试：`python -m pytest tests/test_assistant.py -q`，共 44 个（测试里屏蔽了真实 config.py），用假微信和假模型，不需要登录微信。根目录 `test_wxbot.py` 是独立脚本，用 `python test_wxbot.py` 跑。
- 使用说明：`assistant/README.md`；面向用户的测试步骤：`assistant/测试指南.md`。

## 关键配置（config.py 底部）
`ASSISTANT_ENABLE`、`LEADER_LIST`、`CUSTOMER_FORWARD_TARGET`（值班同事）、`DUTY_COLLEAGUE_OPTIONS`、`OWNER_NOTIFY_TARGET`（给用户本人的提醒，默认文件传输助手）、`CUSTOMER_LIST`、`CUSTOMER_IGNORE_LIST`、`CUSTOMER_GREETING`、`CUSTOMER_ACK_MESSAGES`、`CUSTOMER_ACK_COOLDOWN_MINUTES`、`CUSTOMER_HUMAN_ACTIVE_MINUTES`、`CUSTOMER_MERGE_WAIT_SECONDS`、`LEADER_MERGE_WAIT_SECONDS`、`RELAY_WAIT_SECONDS`、`REPLY_DELAY_MIN/MAX_SECONDS`、`AGENT_MODEL`（必须支持 tool calling）、`ASSISTANT_WORK_DIR`。默认值在 `assistant/settings.py` 的 `DEFAULTS` 里；配置编辑器启动时会自动把缺的键补进 config.py。

## 名称与版本号（用户要求）
- 程序名「**微信小秘**」，版本号写在根目录 `version.py`（配置页标题、浏览器标签、启动窗口都读它，`pyproject.toml` 同步改）。
- 版本规则：**v年.月.日.序号**，从 v2026.12.2.0 开始；当天每小改一次序号加 1（v2026.12.2.1…），换一天从 .0 开始（按改动当天的日期）。每次交付修改都要改 `version.py` 和 `pyproject.toml`。
- 配置页「工作助理 / 值班同事」里有**工作助理总开关**（`/assistant_enable`，切换立即生效；启动时关着、运行中打开也会在约 5 秒内接管，见 `integration.enabled()`）。

## 转给值班同事的格式（2026-12-01 用户要求）
- 这一轮第一次转发附上 `CUSTOMER_FORWARD_HISTORY_DAYS`（5）天内双方的聊天记录，之后只转客户新消息；机器人自己的应答语不转。
- 图片/视频/文件/表情：文字里标「[图片 ①，见下方]」，随后把原件发给同事（`wxbot.WeChat.GetRecentItems` / `DownloadItemMedia`，读本地数据库解出来）；一次最多 `CUSTOMER_FORWARD_MAX_MEDIA`（9）个。链接写标题+网址。
- 语音：用户在电脑微信里开了「语音自动转文字」。转写结果存在消息行 `packed_info_data` 的 protobuf 第 5 号字段（子消息 {1: 状态, 2: 文字}），`wxbot.voice_transcript()` 解析，`WxMessage.voice_text()` 读取；转发写「[语音] 文字」，bot.py 的 `voice_note()` 也会带上文字。已用用户真实语音验证（v3.1）。没转写的语音只写标记（silk 格式同事打不开）。
- 提示语改为「（引用这条消息回复，我会转给X）」，「#编号」答复仍然可用。
- 时间双标（2026-12-02 用户要求）：用户的微信在上海，领导在悉尼，每行写 `[12-02 11:00 SHA | 14:00 SYD]`，悉尼跨日时写日期。`assistant/timezones.py` 自己写了悉尼夏令时规则（本机 Python 没有 tzdata，zoneinfo 用不了）。开关 `CUSTOMER_FORWARD_DUAL_TIME`（默认开）。
- ⏳ 读库和取附件还没在真实微信上测过。
- 坑（v2026.12.2.2 修）：图片/表情消息的文字内容是空的，bot.py 会打「消息内容为空，已忽略」直接丢掉 → `annotate_incoming` 给客户的空消息补 `[图片]` 等占位。
- 坑（同上）：`real_sender_id` 是分片内编号，新客户刚说一句时窗口里没有「我」的证据，会退回 `sender_id==2`，把客户的话标成「我」。私聊判「我」统一用 `wxbot.private_self_ids`（看最近 400 条的 status 证据；我一条没发过就谁都不是我）。

## 语音等转写 + 同事图片转客户（2026-12-03 用户要求，v2026.12.3.10）
- 语音：`assistant/voice.wait_transcript` 每秒读一次 `voice_text()`，转好就走，最多 `VOICE_TRANSCRIPT_WAIT_SECONDS`（30）。领导/工作同事的语音在 `annotate_incoming` 先换成占位「[语音待转文字:N]」，`_run_batch` 里 `_resolve_voices` 再等（不卡监听线程）；转给值班同事时 `_format_items` 只对 30 秒内的新语音等。
- 反向转发：同事（RELAYER、领导、也是值班同事的工作同事）发「#编号 …」/引用转发 → `annotate_incoming` 立刻记下编号（`_relay_cursor`），之后 `MEDIA_RELAY_WINDOW_SECONDS`（120）秒内发的 image/file/video 进每人一条队列（`_media_relay_worker`），等这批「#编号」文字转完（`_relay_inflight`，最多 60 秒）再 `desk.relay_media` 发给客户/群（群里只发文件不额外 @，@ 靠前面那句文字）；原件用 `BotMessenger.media_file`（`DownloadItemMedia`）取，没下载好重试 10 秒。纯值班同事没编号可跟 → 提醒「请先回#编号」。只写「#3」不再报错（静默，等图片）。⏳ 未实机测。

## 配置页界面（2026-12-03 用户选「A 清爽浅色」，v2026.12.3.11）
- 5 个模板顶部的 `<style id="vl-theme">` 是同一份主题（白底、浅灰背景、微信绿 `#07c160`、圆角卡片），旧代码靠 `--vl-*` 变量，改主题只改这块。
- 侧栏分四组（`li.nav-group`：工作助理 / 微信与模型 / 陪聊功能 / 系统），每项 `<a data-target>` 里是 svg 图标 + `<span>` 文字；`data-target` 不能改（JS 和 localStorage 靠它）。
- 顶栏 `#botPill` 用 MutationObserver 跟着 `#botButton` 的 `stop` class 变；按钮文字改成「启动机器人 / 停止机器人」（以前是 Start Bot / Stop Bot）。

## 客户应答时间（2026-12-01 用户要求）
- 用户要求：客户发消息后 **25 秒内**回"请稍等"，在 10～25 秒之间随机。
- 以前是"等客户打完字（10 秒）+ 随机 3～10 秒 + 打字时间"，约 15～24 秒；新客户还要加最多 15 秒的扫描间隔，会超过 25 秒。
- 现在：客户第一条消息一到（`integration.annotate_incoming`）就由 `CustomerDesk.schedule_ack` 排一个定时器，从第一条消息算起随机 `CUSTOMER_ACK_DELAY_MIN/MAX_SECONDS`（10/25）秒后应答，不等合并；到点时再判断真人是否已接手、是否在冷却期。转给同事仍然等客户打完字。
- 新客户靠扫描发现：`DISCOVERY_SCAN_INTERVAL` 改为 5 秒，并把扫描间隔和加监听花的时间从等待里扣掉。

## AI 应答（2026-12-02 用户要求，v2026.12.2.4）
- 用户反馈：客户说 Hello、发图片，机器人都没回（30 分钟冷却期内只回一次），客户不知道我们看到没有。
- 现在 `CUSTOMER_ACK_MODE = 'ai'`（默认）：客户每批消息都由 AI 按内容回一句（两次至少隔 `CUSTOMER_AI_ACK_MIN_GAP_SECONDS` 45 秒），不答具体业务；提示词 `prompts/客服应答.md`（配置页 Prompt 编辑能改）。AI 出错/超时（`CUSTOMER_ACK_AI_TIMEOUT_SECONDS` 6 秒）/太长/输出「不回复」→ 退回固定应答语或不回。30 分钟冷却只对 fixed 模式生效。
- AI 模式下应答到点时刻上限是 25−6=19 秒，留给模型时间，仍保证 25 秒内回。
- 上下文只在内存里（`CustomerDesk._dialog`，2 小时、最近 12 句）。
- v2026.12.3.0：AI 没给出可用的话时发 `CUSTOMER_AI_FALLBACK_MESSAGE`（默认「你好，在的」，配置页「群消息回复」可改，群和私聊共用，`group.fallback_messages()`）；固定模式或留空仍用 `CUSTOMER_ACK_MESSAGES`。
- 模型地址/Key：配置页原有「Chat 模型配置」（DEEPSEEK_*，AI 应答和领导助理都用它）和「图片/表情包识别配置」（MOONSHOT_*），服务商选「其它」即可填任意 OpenAI 兼容地址；bot.py 启动时读，改完要重启机器人。
- 「获取可用模型」按钮调的 `/list_models` 以前**后台根本没有这个路由**（一直 404）。v2026.12.3.1 补上，并加 `/test_model`（「测试模型」按钮，识图区附 64×64 红图）；页面上 Key 是带 * 的隐藏版时按 `key_field` 用 config.py 里的真 Key。智谱地址 `https://open.bigmodel.cn/api/paas/v4`。
- ⚠️ 2026-12-02 用户配置的 `space-bunny-free`（opencode.ai/zen）返回 "Model is unavailable"，那个接口的其它 free 模型也都 429/403。AI 应答和图片识别都用不了，需要用户换一个能用的模型（如 DeepSeek 官方 `deepseek-chat`）。

## 群消息回复（2026-12-02 用户要求，v2026.12.2.6）
- 配置页左侧菜单「群消息回复」（`/group_reply` 接口，改完立即生效）：群名前缀可增删、可勾选（`GROUP_PREFIX_OPTIONS` 全部候选，`GROUP_REPLY_PREFIXES` 已勾选），忽略员工名单 `GROUP_STAFF_LIST`，等待秒数 `GROUP_REPLY_WAIT_SECONDS`（30，实际上下随机 5 秒，用户 2026-12-03 要求）。
- `assistant/group.py` 的 `GroupDesk`：客户说话后等 30～35 秒；期间员工（名单 + 值班同事 + 领导 + 账号自己真人发言）说过话就不回；员工 `GROUP_STAFF_ACTIVE_MINUTES`（10）分钟内聊过也不插嘴；否则 AI（同 `prompts/客服应答.md`）或固定应答语，`SendMsg(at=客户)` 真 @，失败退回文字「@名字」。机器人自己发的回流靠 180 秒内文字匹配排除。
- 接入：`SessionWatcher(on_scan=...)` 每次扫描调用 `integration.listen_customer_groups`，匹配前缀的群自动 `add_listen`；bot.py `message_listener` 在空消息检查之前调用 `on_group_message`（图片也不丢），处理了就 return；`bypass_legacy_features` 对客户群返回 True。
- 员工名字匹配的是 `WxMessage.sender`（群成员的备注/昵称，不是群昵称）。企业微信成员在个人微信库里存的是不带「@公司名」的名字（开发机实测：客服一号、排单、主客服）。
- 坑（v2026.12.2.16 修）：运行中新建的群监听不上。`_S.group_names` 以前永久缓存，新群第一次扫描时 `get_nickname` 返回群 id 本身（库里还没有）或默认名，之后永远不重查；现在 (名字, 时间) 60 秒重查，监听失败 60 秒后重试。`WxMessage._nickname_of` 查不到时 `nickname_map(refresh=True)`（最多 60 秒一次，3.3 万联系人 0.07 秒）。
- v2026.12.3.1：wechatauto 的 `at_member` 选中成员后 `input_text` 会 Ctrl+A+Delete 把 @ 清掉（实机发出的消息没有 @），`wxbot.WeChat._send_at` 自己做：打「@」→ OCR 成员弹层点人 → 直接 Ctrl+V 正文 → `click_send`（`_pending_text=None` 跳过比对）；找不到人抛 RuntimeError，`BotMessenger` 退回文字「@名字」。⏳ 未实机测。
- v2026.12.3.1：群里机器人代答后 `GroupDesk.on_replied = CustomerDesk.forward_group` 转给值班同事，编号登记为「群名\x1f客户名」（`customer.GROUP_SEP`），`relay` 遇到这种编号就发回群里并 @ 客户。AI 判「不回复」或员工已回的不转。
- v2026.12.3.2（用户要求）：图片/表情/文件先过 `assistant/media_reader.py`：图片 `msg.download()`、表情 `wxbot._download_emoji`（CDN），识图用 MOONSHOT_*（`CUSTOMER_MEDIA_VISION`，超时 12 秒），后台线程做完再交给 `GroupDesk.on_message(lag=)` / `CustomerDesk.schedule_ack(lag=)`；内容写成「[表情：意思]」「[图片：内容]」，提示词按意思回。快递单图片「[快递单图片]」、PDF「[PDF文件 名]」→ `receipt_text()` 只回 `CUSTOMER_RECEIPT_REPLY`（收到，谢谢），不问 AI。⏳ 未实机测识图。
- v2026.12.3.4：表情自带文字在消息 XML `<emoji>` 的 `emojiattr`（base64 protobuf {1: 文字}）或 `desc`（{1: {1: 'default', 2: 文字}}）里，`media_reader.emoji_caption` 解析；有就直接「[表情：文字]」不识图。开发机实测 181 个表情 84 个有文字。
- v2026.12.3.5：用户的 MOONSHOT_BASE_URL 填的是 `…/v1/chat/completions`，识图 404；`media_reader.api_base` 和 bot.py 识图处都去掉结尾的 /chat/completions。群里图片/文件原件：`read_media` 返回 (文字, 路径)，`GroupDesk` pending 里 `media` 与 `texts` 一一对应，`forward_group(media=)` 发完文字再 `send_file`（表情不转原件）。
- v2026.12.3.6（用户要求）：群转发和私聊一样带历史：`CustomerDesk._group_items` 按群（`last_forward` 键 `群名\x1f`）判首轮，首轮带 `CUSTOMER_FORWARD_HISTORY_DAYS` 天内全群所有人的话（`GetRecentItems` 现在支持群，项里有 `sender`），固定应答语除外；之后只带别人新说的。最多 `GROUP_FORWARD_HISTORY_MAX_LINES`（150）条，原件名额给最新的，群里表情只写自带文字不转原件。读不到库时退回只转这一批。底层每次最多读 300 行。顺手修了企业微信成员正文前缀「数字@openim:\n」没去掉（`_extract_prefix_sender`）。开发机真实群只读验证过格式。
- 用户怕被微信认出外挂：群转发不写「机器人已先回」「引用这条消息回复…」（功能保留）。其它可能暴露的地方要**先列出来跟用户确认**再删。v2026.12.3.3 用户确认删了：私聊转发的引用提示、转发成功回执（失败仍提示）、「【助理出错】」字样；**保留**转发里的双时区时间和【#编号】抬头。
- ⚠️ 机器人看到的名字是**备注优先**（nickname_map）：开发机上「悉尼:喵喵生活管家」机器人看到的是「Heidi 2」。
- v2026.12.2.15：配置页从微信选人：`/wechat_people?q=`（search_contact）和 `?groups=1`（前缀匹配群的成员，`wechat_accounts.prefix_group_members`），按 WECHAT_ACCOUNT 打开那个号的库，缓存 10 分钟；`GROUP_STAFF_ACTIVE_MINUTES` 配置页可改。
- v2026.12.2.13：勾选项 `GROUP_WECOM_AS_STAFF`（默认关）：发送人 `sender_wxid` 以 `@openim` 结尾（企业微信账号）就算员工；`GroupDesk.on_message(..., sender_id=)`。

## 企业微信接入（2026-12-02 开始，v2026.12.2.8）
- 用户要求：企业微信（5.0.13.8035）和个人微信做成同一个程序，共用 `assistant/`。场景：前缀匹配的外部客户群（客户名后缀 `@微信`，员工 `@公司名` 或在忽略名单，领导用个人微信在群里）；30 秒无员工回复就 @客户 AI 应答，并整理转发给值班同事（企微内或个微）；领导在群里交代的任务走领导任务助理。
- 已做：`drivers/base.py`（`UnifiedMessage`、`ChatDriver`、全局界面锁 `ui_operation()`，用 RLock 防同线程套锁卡死）；`wxbot.WeChat.SendMsg/SendFiles` 已包锁；`drivers/wechat_driver.py` 薄包装；`drivers/wecom_driver.py` 只有找窗口和后台截图；`tools/inspect_wecom.py` 只读探测（输出到 `workspace/wecom_probe/`）。测试 `tests/test_drivers.py`。
- **探测结论（开发机实测）**：聊天界面自绘，UIA 只有 3 个空控件，MSAA 也读不到会话/消息/输入框；子窗口的 Qt 是邮件、CEF 是文档。**uiautomation 方案不可行**。PrintWindow 后台截图可用；Windows 自带 OCR 中文错字多（还有水印干扰）。
- 用户选了截图识别（v2026.12.2.9）。要求：轮询只用本地免费 OCR，不调云端大模型；区域按窗口比例，不写死像素。
  - `drivers/wecom_vision.py`：比例分区（`DEFAULT_LAYOUT`，开发机 986×650 实测）+ `workspace/wecom_layout.json` 覆盖；`LocalOcr`（优先 `rapidocr` 新包，`rapidocr_onnxruntime` 新版不支持 3.13+）；红点按像素颜色（只在 `badge_zone`，避开左侧导航栏）；会话列表/标题/聊天区解析（灰色字=发送人列，缩进的字=图片内容记「[图片]」，浅色=水印丢掉）；`new_messages` 按上次内容的尾巴对齐找新消息。
  - `drivers/human.py`：贝塞尔轨迹+抖动移动鼠标、框内高斯随机落点、高斯停顿、剪贴板文字/文件（CF_HDROP）+ Ctrl+V。
  - `drivers/wecom_driver.py`：每次操作现找窗口（不缓存 HWND）；`poll_once`：红点变了才 OCR 会话列表，前缀匹配的未读群点进去（先核对标题），当前群画面 hash 变了才 OCR 聊天区；第一次看到的群只记基线。发送：锁 → 激活 → 确认标题（不对就点会话/用搜索框）→ 点输入框 → 粘贴 → OCR 校验输入框 → 回车。自己发的回流用模糊匹配排除。
  - `assistant/wecom.py`：`classify_sender`（领导先判，名字去掉 @ 后缀比 LEADER_LIST；员工名单/值班同事/「@非微信」后缀=员工；其它=客户）；`WecomBridge` 复用 `GroupDesk`（新增 `is_staff`、`on_replied` 钩子），回复后按 `WECOM_FORWARD_CHANNEL` 转给值班同事；领导消息合并后交 `LeaderAgent`，群名当「领导」，结果发回群。`integration.setup` 起线程，`WECOM_ENABLE` 打开就 `start_wecom()`。
  - `tools/calibrate_wecom.py`：画框预览 + 写 json（`--auto` 按颜色微调会话列表右边界和输入框，`--set` 手动改）。
  - 开发机只读实测：红点 4 个全对、会话名/标题全对、无变化时一次轮询 0.07 秒、首次 4 秒（加载模型）。**点击、粘贴发送、真 @、发文件都没实机测过**；纯图片（没字）认不出；配置页还没有企业微信设置页（改 config.py）。

## 个人微信防风控节奏（2026-12-02，v2026.12.2.10）
- wechatauto 自带 `rhythm` 模块，所有点击/按键/发送都经过它：弧线轨迹、`rhythm.point` 控件内随机落点、`nap` 只加长的随机等待、`gate` 发送间隔 + 2 分钟突发上限（状态存 `~/.wechatauto/rhythm.json`，跨进程）。
- 以前 wxbot.py 设的是 fast 档（光标 3~6 步近乎瞬移）。现在 wxbot.py 注册了自定义 `balanced` 档并设为默认（8~16 步、间隔 1.2~3 秒、15 条/120 秒、冷却 10~25 秒），实测每条只比 fast 多约 0.4 秒。旧版 wechatauto 字段不同时退回 fast。
- `config.py` 的 `WECHAT_RHYTHM`（DEFAULTS 里有，配置页会自动补键）；环境变量 `WECHATAUTO_RHYTHM` 优先。启动日志打印「拟人节奏档位」。
- 企业微信开发已暂停（用户 2026-12-02 决定改用两个个人微信）。
- 2026-12-03 用户要求**封存**（v2026.12.3.7）：`integration.WECOM_SEALED = True`，启动不开 `wecom-switch` 线程，`start_wecom()` 不传假 driver 时直接返回 None；企业微信代码和测试原样保留（本来就是用到才 import）。恢复改成 False。

## 两个个人微信 = 两套程序各管一个号（2026-12-02，v2026.12.2.11）
- 用户选的方案：复制一套程序（`python tools/make_copy.py`，默认放在「<文件夹>-2」，`program_copy.py` 定规则：代码覆盖、prompts 等只补缺、workspace/记忆不复制、config.py 首次复制时 PORT+1 且 WECHAT_ACCOUNT 清空；副本里 `.copy_source.txt` 记主程序位置，主程序版本更新后副本启动会提醒）。副本**不在 Syncthing 里**，代码更新靠在机器人电脑上重跑 make_copy。
- `wechat_accounts.py`：窗口（标题「微信」、进程 Weixin.exe）→ 进程 → 进程打开的 `…\<账号目录>\db_storage\*.db` → 账号。**psutil.Process.open_files() 在本机会因 `C:\$Extend\$Deleted\…` 拒绝访问整体失败**，所以用 `psutil._psplatform.cext.proc_open_files` 原始列表（wechatauto 的 `guia._get_db` 也用 open_files，同样会失败，已在绑定时替换）。
- `wxbot.create_wechat(WECHAT_ACCOUNT)`（bot.py 用它代替 `WeChat()`）：`choose()` 认不准就抛错拒绝启动（列出所有号）；命名互斥量 `Local\WechatBot_account_<目录>` 防两套管同一个号；`WeChatGUI(hwnd=)` + `WeChatDB(account=)`；多开时图片密钥从这个号自己的进程取；`gui._find_main_window` 换成只找这个号的窗口；`gui._get_db` 直接返回绑定的库；rhythm 状态文件按号分开。控制台标题「微信小秘 - 昵称（wxid）」。
- 跨程序界面锁：`drivers/base.py` 的 `UI_MUTEX`（`Local\WechatBot_UI`），`ui_operation` 先 RLock 再互斥量；`install_wechatauto_lock()` 把 wechatauto `LockManager.process_lock` 换成它。
- 配置页「微信账号」：`/wechat_accounts`（GET 识别）、`/wechat_account`（存 wxid）、`/wechat_account_flash`（FlashWindowEx 闪任务栏）；隐藏字段 `name="WECHAT_ACCOUNT"` 防止 启动机器人 存表单时覆盖。`kill_process_using_port` 遇到另一个文件夹的微信小秘不杀，提示改 PORT 后退出。
- 本机实测（只有一个微信）：识别 benny（bennyzhou88）、错名拒绝、正确绑定、同号第二进程被拒、闪窗口正常。**两个微信同时开、两套同时收发还没实测。**

## Python 版本（2026-12-02，v2026.12.2.12）
- 必须用 **Python 3.13**（3.14 也行）。3.15 装不上：wechatauto-replica 依赖的 zstandard 没有 cp315 安装包，onnxruntime 也没有。
- 企业微信的 OCR 依赖单独放在 `requirements-wecom.txt`（pyproject 里是 `[wecom]` 可选依赖）；`tests/test_wecom.py` 没装 numpy 时自动跳过。

## 禁用表情（2026-12-02 领导要求，v2026.12.2.14）
- 「微笑」表情会显得嘲讽客户，**机器人发的任何文字都不能带**。`humanize.remove_banned_emojis` 按 `BANNED_EMOJIS`（默认 `[微笑]`、`/::)`、`🙂`）删掉；`BotMessenger.send_text`、`WecomMessenger.send_text`、bot.py 原版发送处都过滤，删完为空就不发。`prompts/客服应答.md` 也写明禁用。

## 运行环境（重要）
- **机器人实际跑在另一台电脑上**：路径是 `C:\欧兹德工作\AI工作区\GitHub\wechatbot-work`（Python 3.13）。这台电脑上的 `D:\AI工作区\github\wechatbot-work` 是开发目录。
- 2026-12-03 用户确认：机器人（测试）电脑现在的路径是 `C:\AIwork\GitHub\wechatbot-work`（日志里看到的），上面那个旧路径作废。
- Syncthing 是**单向同步**（2026-12-03 用户说明）：只从这台开发机发到机器人电脑。机器人电脑的 `config.py`、`workspace/`、`workspace/logs/` **不会**同步回来——本机的 config.py 和日志是旧的，不能拿来判断机器人那边的设置；要看日志/设置请用户截图或复制过来。
  - 2026-12-03 起本机 `.stignore` 加了 `/config.py`、`/workspace`（用户同意）：只同步代码，两边的设置和运行记录各管各的。测试电脑那边也要在 Syncthing 里加同样两行忽略规则，否则点「还原本地更改」可能删掉它们。
  - 两边同时改同一个文件会生成 `*.sync-conflict-*` 副本（不要提交）。
  - 本机 `.stignore`（Syncthing 不同步它本身）排除了 `.git`、`__pycache__`、`.pytest_cache`、`*.lock`、`AGENTS.md`。
  - **机器人日志**：v2026.12.2.6 起写到 `workspace/logs/bot_YYYYMMDD.log`（按天、留 14 天），同步过来直接读，不用用户截图。
  - 2026-12-05 起测试机（Lenovo）程序文件夹**反向单向同步**到本机 `D:\AI工作区\Lenovo测试机\wechatbot`（只读参考，别在里面改）。但测试机那边 `.stignore` 忽略了 `/config.py`、`/workspace`，所以这里**没有** config.py、workspace（日志、客户群资料都不在）；`wechatauto_logs/` 有。要看日志得在测试机单独共享 `workspace` 子文件夹（发送）→ 本机 `D:\AI工作区\Lenovo测试机\workspace`（接收）。

## WorkBuddy 混合架构（2026-12-01 本地会话）
- 用户决定：机器人负责收发与分派、轻任务（订单填表、日程）自己做；重型任务（PPT、做图、复杂文件、网页操作）交给 WorkBuddy。
- 接入方式：直接 subprocess 调 `codebuddy -p`（腾讯 `@tencent-ai/codebuddy-code`，即 WorkBuddy 的引擎），**没有用** `LinHaiJ/workbuddy-mcp`（它只是同样调 `codebuddy -p` 的薄壳，MCP 是给 Claude Code 这类宿主用的）。
- 代码：`assistant/workbuddy.py`（任务目录、全局排队、超时杀进程树、收集新文件）+ 技能 `assistant/skills/workbuddy/`（工具 `workbuddy_task`）。配置项 `WORKBUDDY_*` 在 settings.py。
- 权限：默认 `--permission-mode acceptEdits --allowedTools Read,Write,Edit,Glob,Grep`，不跳过确认。`--dangerously-skip-permissions` 由用户自己决定是否打开（Claude 的自动安全检查会拒绝替用户开启它）。
- 本机已装 codebuddy 2.188.0 并登录；用假订单实测：纯文字提取 16 秒全对，安全模式下写 .md 简报 21 秒正确。
- **WorkBuddy 专家（v2026.12.3.8）**：WorkBuddy 召唤过的专家记在 `~/.workbuddy/storage/<用户>/global/expert.json`（`recents`，含 agentName/localPath/expertType），每个专家是 CodeBuddy 插件目录（`agents/<agentName>.md`）。调用 `codebuddy -p --plugin-dir <localPath> --agent <agentName>`（agent 名写错不报错、悄悄用默认身份，所以先核对 md 文件存在）。`assistant/workbuddy_experts.py` 读列表；`WORKBUDDY_EXPERTS`（勾选）、`WORKBUDDY_DEFAULT_EXPERT`、`WORKBUDDY_HOME`；技能工具 `list_workbuddy_experts` + `workbuddy_task(expert=)`。配置页「WorkBuddy 专家」（`/workbuddy_experts` GET/POST、`/workbuddy_expert_test` 让专家一句话自我介绍，不给工具）。开发机实测跟单文员（order-clerk）8 秒正常回答。专家团（expertType=team）未测。机器人电脑上要装 codebuddy、登录、召唤同样的专家。
- **专家的模型/思考深度（v2026.12.4.2 用户要求每个专家单独设）**：`codebuddy --model <id> --effort minimal|low|medium|high|xhigh|max`。`WORKBUDDY_MODEL` / `WORKBUDDY_EFFORT`（通用）+ `WORKBUDDY_EXPERT_MODELS` / `WORKBUDDY_EXPERT_EFFORTS`（{专家英文名: 值}，空 = 跟通用，都空 = 不传参数用 WorkBuddy 默认）；`workbuddy.model_effort()`，`build_args` 和配置页 `/workbuddy_expert_test` 都用它。模型下拉的候选来自 `codebuddy --help` 里 `Currently supported: (...)`（`config_editor._codebuddy_models`，按命令缓存）。实测：只回一个字时换模型差别不大（6～9 秒）。专家的 agents/*.md 里没有写死 model。
- **工作同事派任务（v2026.12.3.9）**：`WORK_COLLEAGUE_LIST`（配置页 WorkBuddy 专家页里加），`roles.WORKER`（在领导之后、客户之前判）。`assistant/colleague.py` 的 `ColleagueDesk`：同事的话**不经过 DeepSeek**，直接交给专家；开头「找/@/让 + 专家名或职业 + 分隔符」点名并记住（sticky），否则默认专家；每人每专家一段对话（`--session-id` 新建、`--resume` 续，cwd 固定 `workspace/colleagues/<名>/`，状态 `workspace/colleague_tasks.json`）；单说「新任务/换个话题…」或「退出…」清掉点名的专家并清空所有对话（v2026.12.3.19 用户要求），「专家名，新任务」只重置那位专家的对话；「专家列表」列出。⚠️ `--resume` 找不到对话时退出码是 0，只输出「No conversation found…」，`run_task` 看到就改用新对话重做。同事发的文件/图片在 `annotate_incoming` → `_worker_attachment` 存进他的目录，下一条任务带上。既是值班同事又是工作同事：先拆「#编号」转客户，其余交专家。运行中新加的同事靠会话扫描 `_start_worker_chat` 接入并补处理。**v2026.12.3.12（用户要求）**：不再先回「收到，交给X处理」——`COLLEAGUE_ACK_DELAY_SECONDS`（15）秒内做完直接回结果，超时或排队才从 `COLLEAGUE_ACK_MESSAGES` 随机挑一句（v2026.12.3.15 用户选：好的，稍等 / 收到，稍等一下 / 稍等，我看看 / 好，马上；旧键 `COLLEAGUE_ACK_TEXT` 已不用——换新键名是因为配置页会把旧默认值写进 config.py）；出错回「这个没弄好，麻烦再发一次试试（原因）」；每条任务附 `colleague._TONE`，要求像同事发微信、不暴露 AI/WorkBuddy/专家/目录等字眼。开发机用真 CodeBuddy + 跟单文员跑通两轮（64 秒，生成 csv/txt 并记得上下文）；**没在真实微信上测过**。
- 坑（v2026.12.3.14 修）：bot.py 给消息加「[2026-12-03 Thursday 22:52:26] 」前缀，`ColleagueDesk._handle` 没去掉，点名专家永远不在开头 → 现在先 `strip_timestamp`。
- 坑（v2026.12.3.16 修）：配置页 `initWorkBuddy` 以前只在点左侧菜单时 `load()`；页面记住上次的标签直接停在这页时什么都没读，显示开关关、名单空，用户一改 `save()` 就把空的专家/同事名单写回 config.py。现在打开就 load，`loaded` 前 save 拒绝。
- **同事等待时间（v2026.12.3.17 用户要求）**：同事停下多少秒才把消息合并交给专家，每人可设：`WORK_COLLEAGUE_WAIT`（{名字: 秒}，和默认相同的不存）> `COLLEAGUE_MERGE_WAIT_SECONDS`（20）；`integration.colleague_wait`；配置页同事行里的数字框，走 `/workbuddy_experts` POST 的 `waits` / `wait_default`。以前用 `LEADER_MERGE_WAIT_SECONDS`。
- **查看对话网页（v2026.12.3.13）**：CodeBuddy 按运行文件夹分开存对话（`~/.codebuddy/projects/<路径编码>/<会话>.jsonl`），网页版 `codebuddy --serve --open` 只显示启动时所在文件夹的对话（用户实测：在默认位置打开是空的，cd 到 `workspace\colleagues\<名>` 才有）。配置页按钮 `/workbuddy_web`（GET 列 colleagues/* 和最近 15 个 workbuddy/*；POST {key} 只允许这两个目录下）用 `cmd /c "title … && codebuddy --serve --open"` + CREATE_NEW_CONSOLE 开窗口，`_wb_web_procs` 防重复开。开发机实测能起服务。
- **定时任务（v2026.12.3.21 用户要求）**：`assistant/schedule.py` 的 `ScheduleDesk`。只给工作同事用（`_run_batch` WORKER 分支里、交给专家之前；开头点名专家的不走定时）。`looks_like_schedule` 先用关键词过滤（含「提醒」，或时间词 + 给/在…发），再用 Chat 模型按 `PARSE_PROMPT` 解析成 JSON（模型说不是定时就照常交给专家）。提醒自己：直接定、到点只发内容（用户选格式 C）；发给别人/群：`make_db_resolver` 在微信库里模糊找（名字含这几个字、不分大小写，v2026.12.4.0 用户要求；多个就列出来回数字选，`_choosing`），，先回确认，「确认/取消」（有待确认时 `wait_seconds` 只等 RELAY_WAIT）。存 `workspace/schedules.json`（配置页 `/schedules` 也读写，所以每次用前比 mtime 重读）。`tick` 每 10 秒；晚 `SCHEDULE_LATE_GRACE_MINUTES`（30）分钟内照发，再晚标 missed 通知设的人，可「补发 N」；发送失败也通知。时间不限（用户要求）。⏳ 没用真模型测过解析（开发机的 space-bunny-free 不可用），没实机测。
- 待定：用户提到"把表格上传到下单平台"需要浏览器操作，平台和流程还没确定。

## 任何群里 @机器人（2026-12-04 用户要求，v2026.12.4.3）
- 用户的选择：只认自己人（`group.staff_names()` + `WORK_COLLEAGUE_LIST` + 勾选时企业微信账号），客户 @ 不理；上下文「智能分析」= 把群里最近 `GROUP_AT_CONTEXT_MINUTES`（30）分钟的聊天 + 最多 `GROUP_AT_MAX_MEDIA`（9）个图片/文件（存到 `workspace/colleagues/全公司/群资料/<群>_<时间>/`）交给专家，专家自己判断用哪几张；专家记忆**全公司共享**（所有群的 @ 都记在 `group_at.SHARED`=「全公司」名下，复用 `ColleagueDesk`，私聊同事仍各自一份）；群里设的提醒发回这个群并 @他，「提醒大家/所有人/各位」不 @。
- `assistant/group_at.py` 的 `GroupAtDesk`：挂在会话扫描 `on_scan` 上（依赖 `CUSTOMER_AUTO_DISCOVER`，默认开）。第一次只记基线；群的 last_time 变了就 `GetRecentItems(群, since)` 读新消息，`at_wxids(msg)` 解析 source 里的 `<atuserlist>`（**要带 shard 读 `get_message_row`**，local_id 跨分片重号，不带会读错行、刷警告）；含机器人 wxid 且是自己人 → 等 `GROUP_AT_WAIT_SECONDS`（8）秒 → 先试定时（`ScheduleDesk.handle(group_owner(群, 人))`），不是就交专家。`(群, local_id)` 去重。等确认/选人时群里不 @ 的「确认」「2」也认。
- `ScheduleDesk` 的 owner 可以是「群名\x1f人名」（`schedule.group_owner`/`split_owner`），`_say` 发回群并 @；任务 `at: False` 表示提醒大家。`ColleagueDesk.handle(who, msgs, reply=, speaker=, context=, files=)`：reply 是 `group_at.GroupReply`（第一句 @人）。
- 监听名单里、又不是客户群的群（原版陪聊群）跳过，避免和原来的群聊回复重复。开发机真实数据只读验证：能读出 atuserlist、上下文和图片能存成文件（没下载原图时是缩略图）。⏳ 未在真实微信上测（回复真 @、提醒发群）。

## 员工群 + 自动点原图（2026-12-04 用户要求，v2026.12.4.4）
- 用户选：员工群「每条消息、图片、文件都存进公司资料；每隔一会儿把新消息交给专家，需要才回，没必要不出声」；点原图「只在交给专家时点」。
- `EMPLOYEE_GROUP_LIST`（配置页 WorkBuddy 专家页「员工群」，`/workbuddy_experts` POST `employee_groups` / `employee_wait`；群名提示走 `/wechat_people?gq=` → `wechat_accounts.search_groups`）。`GroupAtDesk._check`：员工群每条（含自己发的）`_archive` 写 `colleagues/全公司/员工群资料/<群>/YYYY-MM-DD.md`，图片/文件 `download`（不点界面）存到 `附件/`；不 @ 的进 `_batches`，`flush_due`（每次扫描）在停下 `EMPLOYEE_GROUP_WAIT_SECONDS`（60）秒或攒满 `EMPLOYEE_GROUP_MAX_WAIT_MINUTES`（5）分钟时交给 `ColleagueDesk.handle(SHARED, ..., passive=True)`；员工群里人人都能 @（不查自己人名单），员工群不受 skip_group（陪聊群）限制。
- `ColleagueDesk` passive：不认口令、不回「稍等」、出错不说，提示词加 `colleague._PASSIVE`，专家答「不回复」（`is_silent`）就不发；专家结果里 `群资料`/`员工群资料` 下的文件（`_is_material`）不当成品发出去。
- 点原图：`wxbot.WeChat.FetchImageOriginal`（先 `download_image(tier='full', shard=)`，没有才在 `ui_operation` 里 `download_image_original(chat_name=群名, shard=)`），`integration._fetch_original` 外面再套发送锁。`GroupAtDesk._media_path` 只在要交给专家（@ 的上下文、员工群一批）且拿到的是 `_thumb` 时点，每次最多 `GROUP_AT_ORIGINAL_MAX`（5）张，最新的优先。⏳ 点原图、员工群旁听都没实机测。

## 群里 @ 后专家「看不到图」（2026-12-04 实机，v2026.12.4.5）
- 实机：14:18 @「上面两张同行报价分析一下」，图是 13:17 发的；@ 完 20 秒才引用「这张」「还有这张」。三个原因：① 只带 30 分钟内的聊天；② @ 后只等 8 秒，引用的两句没算进任务；③ `DownloadItemMedia` 不认 save_dir，员工群存档写的是微信缓存的相对路径（`..\..\..`），专家打不开（14:20 他重发图片，专家仍看不到）。
- 修：`_followups` 等他停下 `GROUP_AT_QUIET_SECONDS`（25）秒、从 @ 算最多 `GROUP_AT_FOLLOW_MAX_SECONDS`（90）秒，接着说的拼进任务，记进 `_claimed`，员工群旁听不再交；`GROUP_AT_WAIT_SECONDS` 不用了（旧值已写进各人 config.py，所以换新键）。`context()` 文字 30 分钟（不够 `GROUP_AT_MIN_LINES` 20 条往前补，跨天写日期），图片/文件看 `GROUP_AT_MEDIA_HOURS`（24）小时，引用的最先。`wxbot.WeChat.GetQuotedItem`：引用 XML `<refermsg>` 的 `svrid`/`type` 对 `get_image_rows` 的 `server_id`（文件/视频逐行 `get_message_row`），开发机真实数据验证 18→7、19→8。`_line` 把引用写成「这张 [引用 X 12-04 13:17 发的 图片，已存成文件 …]」。`_archive` 复制进「附件」。`WxMessage._full_row` 现在带 shard 读。
- v2026.12.4.6（用户要求）：群里 @ 后答复没 @ 人——「稍等」用掉了 `GroupReply` 的第一句 @。现在 `GroupReply.ack` 发「稍等」也 @ 但不占第一句，`ColleagueDesk` 的 ack 用 `getattr(out, 'ack', out.text)`。员工群旁听（不 @ 的）回复仍不 @ 人。
- 开发机实测 CodeBuddy 默认模型能用 Read 看懂 jpg（16 秒，价格读对）。专家换成不支持图片的模型就看不到图。

## 模型服务商库（2026-12-04 用户要求，v2026.12.4.7）
- 用户选「服务商库 + 一键从 Cherry Studio 导入」，机器人电脑上也装了 Cherry Studio 并填好 Key（导入只读本机）。
- `model_providers.py`：库存在 config.py `MODEL_PROVIDERS`（[{id,name,base_url,api_key,models:[{id,vision}],source}]，DEFAULTS 里有，配置页会补键）。`read_cherry()` 复制 `%APPDATA%\CherryStudio\Data\cherrystudio.sqlite`(+wal/shm) 再读 `user_provider`（`api_keys` 是明文 JSON [{key,isEnabled}]，`endpoint_configs` 自定义地址）和 `user_model`（capabilities/input_modalities 判能否看图）；内置服务商按 `PRESET_URLS` 补地址（取自 Cherry Studio 2.2.6 安装包：CherryIN `open.cherryin.net/v1`、豆包 `ark.cn-beijing.volces.com/api/v3`、魔搭 `api-inference.modelscope.cn/v1`、Google `generativelanguage.googleapis.com/v1beta/openai`）。开发机实测 6 家导入、`/models` 全部能抓（Google 67、CherryIN 178、硅基 92、智谱 13、豆包 50、魔搭 40）。
- v2026.12.4.9（用户确认删）：「联网搜索配置」页删了 ONLINE_BASE_URL / ONLINE_MODEL / ONLINE_API_KEY 三个输入和它们的初始化脚本（不删脚本会在 DOMContentLoaded 里报 null 中断后面的初始化），改成显示现在的模型 + 指向模型服务商页；表单里没有这三个键，`submit_config` 就不动它们。`SUGGESTIONS` 加了 WeAPIs `https://vg.v1api.cc/v1`。Chat/识图/辅助页上的重复项还留着，用户没决定。
- 配置页「模型服务商」（`/model_providers` GET/POST action=import_cherry/add/delete/set_key/refresh/use）：「用在哪里」把服务商+模型写进原来的键（`SLOTS`：chat→DEEPSEEK_BASE_URL/DEEPSEEK_API_KEY/MODEL，vision→MOONSHOT_*，assistant→ASSISTANT_*，online→ONLINE_*），bot.py 不用改、重启生效；保存后页面自动刷新（否则其它页表单是旧值，「启动机器人」会存回去）。Key 在网页上打码；`/test_model` 支持 `provider` 参数用库里的真 Key。AMD Radeon（`developer.amd.com.cn/radeon/api/v1`）在手动添加的候选里，没测过。

## 配置页给别的电脑访问（2026-12-04 用户要求，v2026.12.4.8）
- 以前 `app.run(host="127.0.0.1")`，别的电脑打不开。现在 `lan_password_problem(config)` 为空（开了 ENABLE_LOGIN_PASSWORD、密码不在 `WEAK_PASSWORDS`、至少 8 位）才绑 0.0.0.0，启动窗口打印 `lan_addresses()`；启动窗口不再明文打印密码。
- `@app.before_request _guard_remote_access`：非本机（127.*/::1）的请求，密码不合格 403；合格则除 login/static 外都要 `session['logged_in']`（不少旧路由没有 login_required，如 /api/log、/bot_heartbeat，所以要统一把关）。本机照旧。登录用 `hmac.compare_digest`，同一 IP 连错 5 次锁 10 分钟（`_LOGIN_FAILS`，内存里）。改密码/关密码要重启配置页才换绑定，但 before_request 每次读 config，关了密码别的电脑立即 403。
- 测试 `tests/test_lan_access.py`（config_editor 要在 fixture 里才导入，收集阶段导入会弄坏 pytest 的输出捕获）。⏳ 没在两台电脑之间实测（防火墙弹窗要点允许）。

## 陪聊检索式记忆（合并 Virtual Life，2026-12-04 用户要求，v2026.12.4.10）
- 原来 `vl_memory_bridge.py` 写死 `D:\.zcode\…\virtual-life`（另一位开发者 fanyuantaier 的电脑），所有电脑上都加载失败、静默退回原版记忆，启动打「[VL] 记忆路由注册失败」。用户给了源码 https://github.com/fanyuantaier/virtual-life（MIT），选「合并」、向量模型「从模型服务商里选」、开关「默认关着」。
- 只取 `memory/forgetting.py`（原样）和 `memory/store.py`（改过）放进 `vl_memory/`（含 LICENSE，上游 16596b8）。store 改动：不 import 上游 config（会和我们的 config.py 撞名），`MemoryStore(db_path, embed=callable)`；去掉 reflect/NO_PROXY；BM25 词频 bug（//2 让单次出现记 0 分）；**排序改成相关度优先**（只给沾边的记忆排名、RRF k 60→5、重要度 0.5+…、被想起次数加成封顶 10 次）——上游公式下搜「悉尼」排第一的是重要度高的「女儿叫朵朵」；换向量模型维度不同时退回 n-gram。
- `vl_memory_bridge.py`：`VL_MEMORY_ENABLE`（默认 False，`settings.get` 在机器人里是动态读，切换立即生效）关着时 `render_memories_block` 返回空、`remember` 不记（`force=True` 给记忆库页手工写入）；写记忆走后台线程队列；向量 `VL_EMBED_BASE_URL/API_KEY/MODEL` 调 `/embeddings`，失败 5 分钟内不再试；库在 `workspace/vl_memory/<名字>.db`（不同步）。bot.py 三处调用没改（写记忆还要原版「启用记忆记录功能」开着）。
- 配置页：「核心记忆管理」顶上开关（`/vl_memory_enable`）+ 链接 `/vl_memory`；模型服务商 `SLOTS['embed']`，模型标「（向量）」（`is_embedding`，排除 rerank），`/test_model` 带 `embed: true` 调 /embeddings 回维度。开发机实测硅基流动 BAAI/bge-m3：「你什么时候去澳洲？」→「下周三要飞悉尼出差」等 4 问全对，每次 0.15~0.25 秒。⏳ 没在真实陪聊里跑过。

## 启动.bat 代替 Run.exe（2026-12-04 用户要求，v2026.12.4.11）
- 用户启动时看到「版本完全免费->倒卖死全家」。来源：原作者 fanyuantaier 的 Run.exe（10 KB .NET 启动器），内嵌 bat 每字节 XOR 0x25，所以 grep 搜不到。它每次升级 pip、装依赖、按 3.9~3.12 装 libs 里的 wxautox4（仓库没有 libs）、跑不存在的 updater.py，最后 `python config_editor.py`。
- v2026.12.4.16：机器人电脑实测 UTF-8 + `chcp 65001` 的 bat 会把中文注释错位当命令执行（报「…依赖变了) is not recognized」）；GBK 在 UTF-8 控制台又乱码。现在 `启动.bat` **只能有 ASCII**（找 python / py -3 → `tools/launch.py`），中文提示、比对 requirements、pip 装依赖、起 config_editor 都在 `tools/launch.py`。
- 原先换成明文 `启动.bat`（UTF-8 无 BOM + CRLF，第一行 ASCII 再 chcp 65001）：找 python / py -3 → `requirements.txt` 和 `workspace/requirements.installed.txt` 不同才 pip 装（阿里+清华镜像）→ `python config_editor.py`，出错 pause。`__init__.py`、MANIFEST.in、文档里的 Run.exe/Run.bat 都改了。

## 用户列表从微信选人（2026-12-04 用户要求，v2026.12.4.12）
- 「用户列表」（LISTEN_LIST）昵称框加 `list="listenSuggest"`，`initListenSuggest` 在 `#listen-list` 上委托 input 事件，调 `/wechat_people?q=&gq=` 同时提示联系人（显示名=备注优先）和群。新加的行同样生效。

## 专家看图被拒绝（2026-12-04 实机，v2026.12.4.13）
- 实机：专家对 `C:\Users\benny\Documents\wechatauto_media\…_40.jpg` 用 ViewImage 被拒、想用 PowerShell 放大缩略图也被拒。开发机用真 CodeBuddy 实测：**专家工作目录（cwd）里的图**原来的 `--allowedTools Read,…` 就能 ViewImage（不用加名单）；**cwd 外面的路径**即使工具在名单里也要审批，`-p` 下直接拒绝。只读 PowerShell（Get-ChildItem 等）是放行的，所以专家能自己找到缓存目录里的原图。
- 原因：交给专家的是缩略图（`m.download()` 当时只有 _thumb），原图后来才到 `wechatauto_media`。修：`DownloadItemMedia(prefer_full=True)`（`integration._download_full`，GroupAtDesk 的 download 用它）先 `download_image(tier='full', save_dir)` 直接存进专家的文件夹；`FetchImageOriginal` 点开原图没等到时再读一次本地（`_local_full_image`）。开发机真实数据：有大图的 7 张直接进目标目录，只有缩略图的照旧。
- 没改：不加 `--add-dir`、不开跳过确认（用户没要求）。

## 专家用 MCP 插件（2026-12-04 实机，v2026.12.4.14）
- 实机：专家调 `mcp__google-drive__updateGoogleSheet` 报「DeferExecuteTool 权限被拒」。CodeBuddy 的 MCP 工具都经 `DeferExecuteTool` 调用。开发机用临时 demo MCP（`--mcp-config … --strict-mcp-config`，不改用户配置）实测：`--allowedTools` 里写 `DeferExecuteTool`、`mcp__demo`、`mcp__demo__工具` **都无效**；`--settings '{"permissions":{"allow":["DeferExecuteTool(mcp__demo__*)"]}}'` 有效，且只放行这个插件（`DeferExecuteTool(mcp__other__x)` 不放行 demo）。
- `WORKBUDDY_MCP_ALLOW`（插件名列表，默认空）→ `workbuddy.mcp_allow_rules` → `build_args` 加 `--settings`（开了跳过确认时不加）。配置页 WorkBuddy 专家页「允许专家用的外部插件」（`/workbuddy_experts` 的 `mcp_allow`；`mcp_known` 读 `~/.workbuddy/mcp.json` 等的插件名，跳过 disabled，只读名字）；输入框可直接贴 `mcp__名字__工具`。用机器人自己的 `default_runner` 实测：放行 demo 返回 4711，只放行 other 时 demo 仍失败。

- v2026.12.4.15：开发机实测 `codebuddy -p` **不读** WorkBuddy 桌面版的 `~/.workbuddy/mcp.json`（用户在 WorkBuddy 里配好 google-drive，`-p` 里没有这个工具；`codebuddy mcp list` 也是空）。`workbuddy.mcp_config_file`：放行名单里、mcp.json 里开着的插件写成 `workspace/workbuddy_mcp/mcp.json`（不在专家工作目录里），`build_args` 加 `--mcp-config`（开了跳过确认也加）。google-drive 条目只有 command/args/env（GOOGLE_APPLICATION_CREDENTIALS 是凭据文件路径，不是密钥）。真 Drive 只读实测：没放行「被拒绝」，放行后找到 6 个文件。

## 点名专家不生效（2026-12-04 实机，v2026.12.4.16）
- 实机：员工群里「@A0喵喵代发 澳洲直邮代购（换行）跟单文员：把三个客户整理到 sheet」走了员工群旁听、默认专家。原因：① 自定义微信号（bennyzhou88，不是 wxid_ 开头）的群消息正文前缀「bennyzhou88:\n」`_extract_prefix_sender` 认不出，没去掉；② 读不到 atuserlist 时没有后备；③ `strip_mention` 按空格切，机器人名字中间有空格只去掉前半截，「澳洲直邮代购」挡在点名前面。
- 修：`WxMessage.__init__` 群消息前缀等于行里的 `sender_username` 就去掉（拿不到 sender_username 时按微信号规则 `[A-Za-z][A-Za-z0-9_-]{5,19}`）；`group_at.mentions_me`（正文含「@名字」后跟 \u2005/空格/换行/结尾）做 at 后备；`strip_mention` 先整段去掉完整名字。开发机真实数据：15 个群 1044 条、43 个自定义微信号的人，前缀残留 0。
- 「查看对话网页」：`workbuddy.web_launch_args` 把放行规则写 `workspace/workbuddy_mcp/settings.json`、插件写 mcp.json，`/workbuddy_web` 启动 `--serve` 时带上（经过 cmd，所以用文件路径）。文件形式的 `--settings` 用假表格编号实测通过（返回「Requested entity was not found」= 权限已过）。
- 用户问能否改成 `-p -y`：解释了风险（微信里的人都能间接让专家执行任意命令），没替用户打开；开关仍是 config.py 的 `WORKBUDDY_SKIP_PERMISSIONS`。
- `tools/sheets_append.py`（用户要的不依赖插件的写表脚本，gspread + 服务账号）没提交。

## 客户群记忆（2026-12-05 用户要求，v2026.12.5.0）
- 用户选：补 90 天、用 Chat 模型整理（用户在**开发机**上跑 llama.cpp + Qwen3-8B-Q5_K_M，3060 12GB，`-c 16384`、4 个 slot、`--host 0.0.0.0 --api-key`；机器人电脑要填开发机的局域网地址，开发机关机时 AI 应答退回固定句、整理暂停）、转给值班同事时附「进行中的事」、档案存电话地址。
- `assistant/group_memory.py` 的 `GroupMemory`：会话扫描 `scan()` 认出前缀匹配的客户群（只改内存），后台线程 `step()` 一小步一小步做：① 有新消息的群 `pull`（`GetRecentItems(since=last_time-1)`，按 时间|local_id|发送人 去重）；② 没补过的群 `backfill`（`GROUP_MEMORY_BACKFILL_DAYS`/`_MAX_ROWS` 5000）；③ 到点的群 `summarize_step` 一次整理一段（`GROUP_MEMORY_CHUNK_CHARS` 5000 字，旧档案 + 这段 → 新档案）。新消息攒够 `GROUP_MEMORY_MIN_NEW`（5）条且安静 `GROUP_MEMORY_QUIET_MINUTES`（10）分钟才整理；出错 5 分钟后再试。
- 文件在 `workspace/colleagues/全公司/客户群资料/<群>/`（放在专家共享文件夹里，专家能直接读）：`聊天记录/YYYY-MM.md`、`档案.md`、`待整理.txt`；`state.json` 进度；配置页写 `requests.json`（rebuild / summarize），机器人取走。行格式 `[YYYY-MM-DD HH:MM] 名字：内容`，自己的号写「我方」，员工名单里的人加「（员工）」，机器人固定应答语不记。
- 提示词 `prompts/客户群档案.md`（配置页 Prompt 编辑能改），档案固定标题（`## 进行中的事` 被 `open_items` 解析）。`tidy()` 合并「## 客户」里同名的行、只留后 25 位——本机 Qwen3-8B 实测会把同一客户写好几行。
- 用处：`GroupDesk._ai_text` 用档案（`PROFILE_HINT`：不许说价格/时间/地址/电话）+ 记录里这批话之前的 `GROUP_MEMORY_CONTEXT_LINES`（20）句代替内存里的 2 小时 15 句；`make_ack_writer` 把档案单独一段。`CustomerDesk.forward_group` 这一轮第一次转时 header 后面加「进行中的事：…——」。`GroupAtDesk.context` 加档案和聊天记录位置。
- `integration.no_think_suffix`：模型名含 qwen3 时 user 消息末尾加 `/no_think`（客服应答和整理都加）。`make_summarizer` 超时 `GROUP_MEMORY_AI_TIMEOUT_SECONDS`（300）。
- 配置页「群消息回复」最下面「客户群记忆」：开关 + 天数（`/group_memory` GET/POST action=settings/save/rebuild/summarize），每个群可展开看/改档案。
- 开发机真实数据（没有 喵249 群，用一个 100 多人的团购群）：90 天 4995 条读出 110 秒（一次性），Qwen3 每段 ~130 条 17～24 秒，档案内容基本对。⏳ 没在机器人电脑、真实客户群上跑过。

## 客户群：不 @、少出声、像真人（2026-12-05 用户要求，v2026.12.5.1）
- 用户要求：客户群不 @ 客户（员工群、群里 @机器人找专家的答复、群提醒照旧 @）；机器人更常不出声，客户急了才回；口气像真人；客服模型和整理模型分开、各一个配置菜单。
- 不 @：`GroupDesk._fire` 发送 `at=None`；`CustomerDesk.relay` 发回群也不 @。`GroupDesk(quiet=True)` 是个人微信客户群的新行为；企业微信桥接（封存）传 `quiet=False` 保持旧行为（每批都回、@）。
- 少出声：`_waiting()` 从客户群记忆的记录（没有就用内存对话）往回数到我们（我方/员工）最后一次说话，得出 (等了几分钟, 没人回的条数, 急不急)；急 = `_URGENT` 关键词（急/人呢/怎么还没/？？…）或 ≥4 条或 ≥15 分钟且 ≥2 条。不急且等了不到 `GROUP_QUIET_MINUTES`（10，配置页「群消息回复」可改）→ 不问 AI、不出声，只转给值班同事（`trivial()`「好的/谢谢/嗯/表情」不转），并排一个 `_recheck` 到点再看：员工/机器人都没回、他也没再说 → 问 AI 回一句（不再转）。急或等够了才问 AI；AI 说「不回复」也照样转。AI 用不了时只有急了才发固定句。**本机 Qwen3-8B 实测让模型自己判断要不要出声会乱回（客户问「有单子了吗」回「有单子了哈」），所以出不出声由代码决定，模型只负责措辞。**
- 像真人：新提示词 `prompts/客户群应答.md`（私聊仍用 `客服应答.md`），`make_ack_writer(prompt=, ask=)`；context 开头「【」块：档案、`STYLE_HINT` 同事口气例句（`GroupMemory.style_examples`：这个群记录里「（员工）」的话 + 「我方」真人说的，排除 `bot_sent.json` 里机器人发过的和 `_BOTTY` 客服腔，不够 6 句从别的客户群补，缓存 10 分钟）、【现在的情况】。`GroupMemory.record_bot_send` 挂在 `BotMessenger.on_sent`，记录里机器人发的写「我方（自动回复）」。回复去掉开头 @。本机 Qwen3 试：急/等久时回「绵羊油是吧，我看下哈」「嗯嗯 800g那个我问下」，「好的谢谢」不回复，0.2～0.4 秒。
- 模型分开：`integration.MODEL_SLOTS` / `model_client(slot)`：ack = `CUSTOMER_ACK_BASE_URL/API_KEY/MODEL`，memory = `GROUP_MEMORY_BASE_URL/API_KEY/MODEL`；地址空 = 用 Chat 模型的 client（模型名填了就换），地址填了按 (地址, Key) 缓存 OpenAI client；动态读，改完立即生效。配置页「微信与模型」下「客服应答模型」「档案整理模型」（`.model-slot` 共用脚本，`/model_slot` GET/POST，Key 打码、带 * 不改；获取模型/测试走 `/list_models` `/test_model`，地址空时用 Chat 的地址和 `DEEPSEEK_API_KEY`）；`model_providers.SLOTS` 也加了 ack / memory。`/test_model` 对 qwen3 加 /no_think。
- ⏳ 没在真实客户群跑过。

## 测试机实测后修（2026-12-05，v2026.12.5.2）
- 测试机实测客户群记忆、少出声都跑通（喵261 客户发地址+订单，先转 Heidi，10 分钟没人理才回「雅培那个我看看」）。
- 档案毛病：「进行中的事」留着几个月前的「等客户确认」；喵5555 把员工「悉尼：喵喵生活管家（员工）」写成客户、客户「记得」写进负责的同事。`group_memory.clean(profile, now, staff, open_days)`：去掉超过 `GROUP_MEMORY_OPEN_DAYS`（14，0=不去）天的进行中事项（行首日期 2026-11-09 / 11-09 / 11月9日，没日期的留着），一条不剩写「无」；「客户」里名字带「（员工）」/员工名单/我方的行删掉；「负责的同事」里是客户又不是员工的删掉；每段完全相同的行去重。整理写入时和 `GroupMemory.profile()` 读的时候都跑（所以旧档案不用重整理）。提示词也加了两条。
- 转给值班同事的图片：`BotMessenger.media_file` 用 `DownloadItemMedia(prefer_full=True)`（以前发的是 _thumb）。
- `WxMessage.download` / `_download_thumbnail` 带 `shard`（日志「local_id=7 在 2 个分片都有」）。
- 「拒绝访问」读库：wechatauto `_open_unlocked` 里 `os.replace(tmp, dst)` 撞上别的线程开着 dst。`wxbot._install_db_replace_retry()` 包一层：PermissionError → 清掉这次的 tmp、0.5 秒后重试一次 → 还不行用旧副本只读打开（没有旧副本就照样抛）。
- 测试机识图模型 429「RPM limit exceeded」，要用户换模型（没改代码）。

## 客户群记忆全量整理（2026-12-05 用户要求，v2026.12.5.4）
- 用户选：已整理过的群从头重新整理（不是只补更早的）；档案 3000 字、每位客户地址/电话各留最近 5 个；每段歇 10 秒、群里有人说话先让路。
- `GROUP_MEMORY_BACKFILL_DAYS` = 0 表示全部（DEFAULTS 改成 0；各人 config.py 里已写 90，要在配置页改成 0）；全量时上限 `GROUP_MEMORY_FULL_MAX_ROWS`（200000），按天时仍用 `BACKFILL_MAX_ROWS`。
- 分页读：`wxbot.GetRecentItems(offset=)` → `db.get_messages(limit, offset)`（从最新往前跳 offset 条）。`GroupMemory.backfill` 一次一页（`BACKFILL_PAGE` 1000），进度存 state 的 `bf`（since/offset/last/keys/count/page/oldest），每页写 `<群>/.读历史/pNNNNN.json`（[key, 行]）；读到空页才拼：页倒序、按 `_key` 去重（读的时候来新消息会让后面的页错几条），第一页以后比第一页最新时间还新的丢掉（之后 pull 读）。读失败 retry_at 5 分钟（以前补历史没看 retry_at，会死循环重试）。开发机真实大群：7 页 5725 条到 2024-08-21，每 1000 条约 60 秒，页间重复 1 条已去。
- 重新整理（rebuild，`requests.json` 的 rebuild 支持 `'*'`）且有旧档案、读到了历史 → `shadow`：整理写 `档案.重建中.md`（`PROFILE_NEW`），`profile()` 仍读旧 `档案.md`；待整理清空时 os.replace 换上。重读期间新消息追加进同一个待整理，所以新档案也包含。一条历史都没读到就不动旧档案。
- 节奏：`_loop` 每次 summarize 后歇 `GROUP_MEMORY_REST_SECONDS`（10），读历史每页歇 0.5 秒；任何客户群 `seen` 在 `GROUP_MEMORY_BUSY_PAUSE_SECONDS`（60）秒内就不整理（pull/读历史照做）。
- `cap_contacts`：「客户」行里 收货人/地址、电话… 按「、」分只留最后 `GROUP_MEMORY_MAX_ADDRESSES`（5）个，在 `clean()` 里做。提示词改 3000 字、新地址写后面。
- 配置页：天数 0～3650（0 = 全部，以前 `or 90` 会把 0 显示成 90）、「全部重新整理」按钮、进度（已读 N 条读到哪天 / 重新整理中还有 N 条已整理到哪天）。state 新字段 `done_to`、`shadow`、`bf`。
- ⏳ 没在机器人电脑上跑过全量。

## 同事「稍等」门槛（2026-12-05 用户要求，v2026.12.5.5）
- 实机：benny（工作同事）问天气，专家 22 秒答完，15 秒时先回了「稍等，我看看」，2 秒后答案就到，显得累赘。用户选：门槛改 40 秒、加到配置页。
- 新键 `COLLEAGUE_ACK_AFTER_SECONDS`（40，0 = 从不先回「稍等」）；旧键 `COLLEAGUE_ACK_DELAY_SECONDS`（15）已写进各人 config.py，所以换新键，旧键不再读。配置页「WorkBuddy 专家」同事名单下「专家做了 N 秒还没做完，才先回一句稍等」（`/workbuddy_experts` 的 `ack_after`）。
- 同事合并等待秒数（每人 / 默认）现在可以填 0（`_wait_num` 0～300，`colleague_wait` 下限 0）；页面 JS 不能用 `|| 默认值`（会把 0 变成默认），用 `secs()` / `wdef()`。

## 定时：每隔 N 小时 / N 天、结束日期（2026-12-05 用户要求，v2026.12.5.6）
- `schedule.py` repeat 新增 `hours`（`every` 小时，可小数、最短 0.5；`window` [开始, 结束] = 每天从开始起每隔 N 小时到结束为止，没有 window 时按 `start` 第一次的时间排格子）、`days`（`every` 天，`start` 日期 + `time`）；任何重复都可带 `until`（含那天），`next_time` 过了 until 返回 None → tick 删任务并通知「编号 N 到 MM-DD 结束了」。`repeat_text()` 给出含时间和结束日期的完整说明（`_line`、`_when_txt`、配置页 `/schedules` 都用它）。
- 第一次时间：hours 没说钟点 = 现在 + N 小时；说了钟点但已过 = 那个格子里现在之后最近的；days 那天钟点已过 = 今天/明天。
- `make_llm_parser`：Qwen3 不加 `/no_think` 会把 400 token 用在思考上、内容为空（本机实测 5 句 4 句失败），现在加了并去掉 `<think>`。本机 Qwen3-8B 实测：「每隔 2 小时」「9 点到 6 点每隔两小时」「每隔3天…到月底」「每天…到12月20号」都对；「隔一天晚上8点」把时间写进 window，代码兜底。
- ⏳ 没在真实微信上测。

## 同事的记事本（2026-12-05 用户要求，v2026.12.5.7）
- 用户选：各人一本 + 公司一本；用户叫记 + 专家觉得重要也记；每次任务自动带上。
- `assistant/notebook.py`：`workspace/colleagues/<名>/记事本.md`、`colleagues/全公司/记事本.md`（群里 @、员工群旁听的 who 就是全公司，`colleague.SHARED_BOOK` = `group_at.SHARED`）。每行「N. [时间] 内容（谁记）」，个人本不写谁记。
- 口令（`notebook.command`，`ColleagueDesk._handle` 里、点名专家之前，不问专家）：「记住/帮我记一下/记下…」、「记到公司…」、「记事本/我的记忆」、「公司记事本」、「忘掉第 N 条」「删掉(公司)记事本第 N 条」（不带「记事」的「删掉 3」不认，免得和定时混）。「记住上面这个」这类要上下文的（`_NEEDS_CONTEXT`）交给专家。同样内容不重复记。
- 专家：`NOTE_HINT` 让它在答复末尾写「【记下】…」「【记到公司】…」，`take_notes` 取出并从答复里删掉；只有记录没别的话时回「好，记下了」；旁听时只记不说。记事本文件不当成品发。
- 自动带上：`prompt_block` 最多 `COLLEAGUE_NOTEBOOK_INLINE_CHARS`（4000）字，最新的优先；截断时告诉专家全文文件名，公司本复制一份 `公司记事本.md` 到这个人的目录（目录外的文件专家读不了）。
- 开发机真 CodeBuddy 实测：说王五地址 → 专家自己记了一条；「换个话题」后问「王五的货怎么发来着」答对（10 秒）。⏳ 没在真实微信上测。
- v2026.12.5.8（用户要求）：配置页「WorkBuddy 专家」工作同事下面「记事本」区块（自带 `<script>`）：`/colleague_notebook` GET ?book= / POST {book, action: add/edit/delete, n, text}；本子 = 全公司 + WORK_COLLEAGUE_LIST + 已有 记事本.md 的文件夹（`_notebook_books`，book 只认这些键）。`notebook.split_item/join_item/edit`（改字保留时间和谁记）。

## 性能（2026-12-04 用户要求，v2026.12.4.1）
- 实测 CodeBuddy 只回一个字也要 7～8 秒（偶尔 29 秒），是它自己的启动+模型，代码改不了。同事消息默认合并等 20 秒（配置页每人可改）。
- `check_inactive_users` 以前在任何消息发送中（`is_sending_message`）都不分派；现在 `integration.takes_batch(who)` 为真（助理处理的角色）就不等，助理本来就在后台线程里处理，发送仍排队。
- 发送标志改用 `bot._send_cond` 条件变量（`_acquire_send_flag` / `_release_send_flag`），send_reply 和 `_assistant_sending_guard` 共用，原子、发完立刻唤醒下一条。
- 同事答复转给客户（`CustomerDesk._send`，只有 relay 用 delay=True）改成 `humanize.relay_delay()`：`RELAY_DELAY_MIN/MAX_SECONDS`（1/3），不加打字时间。旧 `REPLY_DELAY_*` 已写进各人 config.py，所以换新键名。

## 实机状态
- ✅ 用户已在真实微信上测试通过客服前台：应答、转发给同事、「#编号」转回客户。
- ✅ 「值班同事」配置页：用户在 Windows 上用过（值班同事设为美杜莎Heidi）。
- ⏳ 领导任务智能体（Excel/日程）：只有单元测试，**没有实机测过**。需要一个支持 tool calling 的付费模型，比如 DeepSeek 官方 `deepseek-chat`。默认的免费端点不适合处理客户和订单数据。
- ⏳ 新好友自动打招呼：需要用户在手机微信里关闭"加我为朋友时需要验证"，底层库不能自动通过好友申请。还没测。

## 踩过的坑
- 配置网页点 **启动机器人 时会先把网页表单存回 config.py**。所以用记事本改完 config.py 后，必须先**刷新网页**再启动，否则改动会被覆盖。
- 出厂的 `LISTEN_LIST` 里有占位用户「微信名1」，不删掉的话启动时会报"添加监听用户失败"并退出。要在网页的用户列表里把它删掉。
- 配置网页的"保存配置"：v2026.12.5.3 起机器人运行中也能保存（用户嫌每次都要先停）。`saveConfig(askRestart)`：「保存配置」按钮在运行中保存完 confirm 问要不要重启 → `/restart_bot`（stop_bot → 等 2 秒放开账号锁 → start_bot）；不重启则工作助理那些动态读的设置立即生效、bot.py 启动时读的等下次重启。导入配置/恢复默认/保存上下文仍要求先停。
- `vl_memory_bridge.py` 写死了 `D:\.zcode\...` 路径，在用户电脑上无效，但调用处都包了 try，会静默跳过。
- 原版配置页本身就有两个 JS 报错（某元素为 null），不是我们改出来的。
- 日志打印在黑色窗口里，同时写到 `workspace/logs/`；助理相关的行以 `[助理]` 开头。

## 下一步（按优先级）
1. 群消息回复（v2026.12.2.6 已做，⏳ 未实机测）：验证真 @ 是否成功（失败会退回在文字前写「@名字」）、员工名字与日志里的 sender 是否一致。群里机器人代答后会转给值班同事（v2026.12.3.1）。
2. 陪跑订单整理：拿领导的真实消息和模板调 `skills/excel_template/SKILL.md`。先配好 `AGENT_MODEL` 和 `LEADER_LIST`。
3. 日程：拿真实场景测 .ics 导入 WPS 日历的效果。
4. 可能的增强：
   - 同事发给客户的图片/文件目前只能手动转；
   - 配置页加上助理的总开关和领导名单；
   - 同事长时间没回复时，提醒客户"还在确认中"。
