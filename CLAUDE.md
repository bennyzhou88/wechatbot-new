# 项目交接说明（给在本地继续工作的 Claude 看）

这个文件会被本地的 Claude Code 自动读取。前面的工作是在云端会话里做的，这里记录了需求、已做的事、踩过的坑和下一步。

## 用户与协作方式
- 用户不是程序员，用中文交流。需要**一步一步、能直接照做**的指导（点哪里、粘贴什么），不要只给概念。
- 用户的程序目录：`D:\AI工作区\WechatBot\wechatbot-new-claude-intelligent-darwin-x6npz4`。这个目录是从 GitHub 下载的 ZIP 解压出来的，**不是 git 仓库**。
- 代码仓库：`bennyzhou88/wechatbot-new`（公开），开发分支 `claude/intelligent-darwin-x6npz4`。
- 用户用 `一键更新.bat` 从这个分支拉代码（见下文）。**在本地直接改文件之后，不要再让用户运行一键更新**，否则本地改动会被 GitHub 上的版本覆盖（旧文件会备份到 `backups/`）。除非本地改动已经推送到这个分支。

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
- `tools/update.py` + `一键更新.bat`：从 GitHub 拉本分支，**不覆盖** config.py、workspace/、data/、记忆等；prompts/ 和 emojis/ 只补新增文件；覆盖前把旧文件备份到 `backups/`。
- `bot.py` 的 `get_dynamic_config`：同一个键写了多次时取**最后一次**（以前取第一次）；容忍行尾 `# 注释`。
- 测试：`python -m pytest tests/test_assistant.py -q`，共 23 个，用假微信和假模型，不需要登录微信。
- 使用说明：`assistant/README.md`；面向用户的测试步骤：`assistant/测试指南.md`。

## 关键配置（config.py 底部）
`ASSISTANT_ENABLE`、`LEADER_LIST`、`CUSTOMER_FORWARD_TARGET`（值班同事）、`DUTY_COLLEAGUE_OPTIONS`、`OWNER_NOTIFY_TARGET`（给用户本人的提醒，默认文件传输助手）、`CUSTOMER_LIST`、`CUSTOMER_IGNORE_LIST`、`CUSTOMER_GREETING`、`CUSTOMER_ACK_MESSAGES`、`CUSTOMER_ACK_COOLDOWN_MINUTES`、`CUSTOMER_HUMAN_ACTIVE_MINUTES`、`CUSTOMER_MERGE_WAIT_SECONDS`、`LEADER_MERGE_WAIT_SECONDS`、`RELAY_WAIT_SECONDS`、`REPLY_DELAY_MIN/MAX_SECONDS`、`AGENT_MODEL`（必须支持 tool calling）、`ASSISTANT_WORK_DIR`。默认值在 `assistant/settings.py` 的 `DEFAULTS` 里；配置编辑器启动时会自动把缺的键补进 config.py。

## 实机状态
- ✅ 用户已在真实微信上测试通过客服前台：应答、转发给同事、「#编号」转回客户。
- ⏳ 「值班同事」配置页和一键更新：在 Linux 上用浏览器和模拟的目录测过，**还没在用户的 Windows 上跑过**。
- ⏳ 领导任务智能体（Excel/日程）：只有单元测试，**没有实机测过**。需要一个支持 tool calling 的付费模型，比如 DeepSeek 官方 `deepseek-chat`。默认的免费端点不适合处理客户和订单数据。
- ⏳ 新好友自动打招呼：需要用户在手机微信里关闭"加我为朋友时需要验证"，底层库不能自动通过好友申请。还没测。

## 踩过的坑
- 配置网页点 **Start Bot 时会先把网页表单存回 config.py**。所以用记事本改完 config.py 后，必须先**刷新网页**再启动，否则改动会被覆盖。
- 出厂的 `LISTEN_LIST` 里有占位用户「微信名1」，不删掉的话启动时会报"添加监听用户失败"并退出。要在网页的用户列表里把它删掉。
- 配置网页的"保存配置"只能在机器人停止时使用（`/submit_config` 会拒绝）。
- `vl_memory_bridge.py` 写死了 `D:\.zcode\...` 路径，在用户电脑上无效，但调用处都包了 try，会静默跳过。
- 原版配置页本身就有两个 JS 报错（某元素为 null），不是我们改出来的。
- 日志打印在黑色窗口里，助理相关的行以 `[助理]` 开头。

## 下一步（按优先级）
1. 让用户在 Windows 上跑一次一键更新，验证"值班同事"页面。
2. 陪跑订单整理：拿领导的真实消息和模板调 `skills/excel_template/SKILL.md`。先配好 `AGENT_MODEL` 和 `LEADER_LIST`。
3. 日程：拿真实场景测 .ics 导入 WPS 日历的效果。
4. 可能的增强：
   - 同事发给客户的图片/文件目前只能手动转；
   - 配置页加上助理的总开关和领导名单；
   - 同事长时间没回复时，提醒客户"还在确认中"。
