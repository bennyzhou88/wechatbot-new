# 工作助理框架

在原来的聊天机器人上加了两条通道，原有功能不受影响（总开关 `ASSISTANT_ENABLE = False` 时完全是原版行为）。

```
微信消息 ──► 身份路由
              ├─ 客户 ─► 客服前台：只回"在的/请稍等"+ 转给真人
              ├─ 领导 ─► 任务智能体：大模型选技能、调工具，干完回复领导
              └─ 其他 ─► 原来的聊天逻辑
```

## 一、启用

1. 在 `config.py` 里（或配置页）设置：

   | 配置 | 说明 |
   |---|---|
   | `ASSISTANT_ENABLE = True` | 总开关 |
   | `LEADER_LIST = ['王总', '李经理']` | 领导的微信备注/昵称 |
   | `OWNER_NOTIFY_TARGET = '文件传输助手'` | 客户消息、出错提醒发到哪里。建议换成你的小号或一个工作群，"文件传输助手"在手机上不弹通知 |
   | `CUSTOMER_LIST = [...]` | 已有的老客户（可不填，他们发消息时会被自动发现） |
   | `CUSTOMER_IGNORE_LIST = [...]` | 家人朋友等，不当客户 |
   | `AGENT_MODEL` | 智能体用的模型，**必须支持 tool calling**（DeepSeek 官方 `deepseek-chat`、通义、GPT 等都支持）。留空 = 用 Chat 模型 |

2. 手机微信：**我 → 设置 → 朋友权限 → 关闭"加我为朋友时需要验证"**。
   这样客户一加你就直接成为好友，机器人发现新会话后会打招呼。（目前底层库没有"自动点通过"的接口。）

3. 安装新依赖：`pip install openpyxl`

## 二、客服前台的规则

- 新好友：发一次 `CUSTOMER_GREETING`。
- 客户来消息：等客户停止输入 `CUSTOMER_MERGE_WAIT_SECONDS`（默认 10 秒）后，把这期间的几段合成一批处理；
  `CUSTOMER_ACK_COOLDOWN_MINUTES`（默认 30 分钟）内只回一次应答语。
- 回复前随机等 `REPLY_DELAY_MIN_SECONDS`~`REPLY_DELAY_MAX_SECONDS` 秒，再按字数加一点打字时间（最多 +8 秒）。
- **你本人在这个会话里回过消息，30 分钟内机器人不插嘴**（`CUSTOMER_HUMAN_ACTIVE_MINUTES`）。
- 每批客户消息都会转发到 `OWNER_NOTIFY_TARGET`，由真人回复具体业务。

## 三、领导任务智能体

领导连发几条消息、转发聊天记录、发 Excel 模板，等他停 `LEADER_MERGE_WAIT_SECONDS`（默认 20 秒）后一起交给智能体。

- 领导发来的文件会复制到 `workspace/inbox/`。**微信只自动下载小文件**，大文件需要在微信里点开一次。
- 生成的表格在 `workspace/output/`，日历文件在 `workspace/calendar/`，模板库在 `workspace/templates/`。
- 智能体只能读写 `workspace/` 和领导发来的附件，碰不到电脑上的其它文件。
- **发给领导以外的人，一律先问领导**：登记成"待确认"，领导下一条消息确认后才真的发出（代码里强制，不靠模型自觉）。

## 四、技能（逐步补充）

每个技能是 `assistant/skills/` 下的一个目录：

```
skills/你的技能/
    SKILL.md    开头写 name、description（智能体靠它判断什么时候用），正文写步骤、规矩、话术
    tools.py    可选：需要新能力（读写某种文件、调某个系统）时才写
```

现有技能：

| 技能 | 做什么 | 状态 |
|---|---|---|
| `excel_template` | 按领导给的模板（或"上次那个模板"）把订单整理成 Excel | 框架完成，等真实订单来调 |
| `calendar_event` | 把聊天里说的事整理成日程，生成 .ics 和文字摘要，领导确认后发给参与人 | 框架完成；WPS 日历见下 |

很多业务技能**只要写 SKILL.md**，内置工具（回复领导、发文件、读聊天记录、通知真人、发给其他人）就够用了。
陪跑时把领导的习惯、常见要求、踩过的坑写进对应的 SKILL.md，下次就照着做。

### 关于 WPS 日历
WPS 桌面版日历没有公开接口，机器人没法直接往里写。目前的做法：生成 `.ics` 文件和文字摘要，
发给领导确认，再发给参与人，同时提醒你在 WPS 日历里建日程。
- 如果公司 WPS 是**企业账号登录（WPS 365）**，开放平台有日程接口（`openapi.wps.cn/v7/calendars/...`），可以做成自动建日程并邀请参与人。
- WPS 日历能不能导入 `.ics` 需要实测。

## 五、测试

```
python -m pytest tests/test_assistant.py -q
```
测试用假的微信和假的大模型，不需要登录微信。
