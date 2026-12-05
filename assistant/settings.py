# -*- coding: utf-8 -*-
"""配置读取。

所有新配置都有默认值：老用户的 config.py 里没有这些键也能启动。
bot.py 在 setup 时把自己的 get_dynamic_config 传进来，这样在配置页改完
不用重启就能生效；单元测试里直接用字典覆盖。
"""
import os

DEFAULTS = {
    # 总开关：关掉时所有钩子放行，行为与原版完全一致
    'ASSISTANT_ENABLE': False,

    # ---- 身份 ----
    # 领导：微信昵称或备注（与会话列表里显示的一致）
    'LEADER_LIST': [],
    # 客户消息转发给谁（负责答复客户的同事）。同事回「#编号 内容」或引用回复，机器人转给客户。
    # 留空 = 发到 OWNER_NOTIFY_TARGET
    'CUSTOMER_FORWARD_TARGET': '',
    # 值班同事候选名单（配置页「值班同事」下拉框里的选项）
    'DUTY_COLLEAGUE_OPTIONS': [],
    # 给你本人的提醒（出错、需要你导入日历等）。默认文件传输助手，手机上也能看到
    'OWNER_NOTIFY_TARGET': '文件传输助手',

    # ---- 客服前台 ----
    # 已有的老客户（微信备注/昵称），启动时就纳入客服；新客户靠自动发现
    'CUSTOMER_LIST': [],
    # 自动发现新的私聊会话（新加的好友、不在名单里的老客户）并纳入客服
    'CUSTOMER_AUTO_DISCOVER': True,
    # 不当作客户处理的私聊（家人、朋友……），按昵称/备注
    'CUSTOMER_IGNORE_LIST': [],
    # 新好友打招呼
    'CUSTOMER_GREETING': '您好，很高兴认识您～有什么需要直接留言就好，我看到后马上回复您。',
    # 客户来消息时的应答，随机挑一句
    'CUSTOMER_ACK_MESSAGES': ['在的，请稍等～', '您好，在的，我看一下马上回复您', '收到，请稍等一下'],
    # 应答时间：从客户发第一条消息算起，在这两个数之间随机（秒）。不受"打完字再处理"的等待影响
    'CUSTOMER_ACK_DELAY_MIN_SECONDS': 10,
    'CUSTOMER_ACK_DELAY_MAX_SECONDS': 25,
    # 转给值班同事时，第一次附上多少天内的聊天记录（之后只转新消息）
    'CUSTOMER_FORWARD_HISTORY_DAYS': 5,
    # 一次最多把多少张图片/文件原件转给同事（再多的只写文字说明）
    'CUSTOMER_FORWARD_MAX_MEDIA': 9,
    # 收到语音后最多等几秒让微信转出文字（转好就走，不会白等）
    'VOICE_TRANSCRIPT_WAIT_SECONDS': 30,
    # 同事回了「#编号 …」（或引用转发回复）之后，这么多秒内发的图片/文件/视频都转给这位客户
    'MEDIA_RELAY_WINDOW_SECONDS': 120,
    # 群客户转给值班同事时，第一次附带的群聊天记录最多几条（只留最近的）
    'GROUP_FORWARD_HISTORY_MAX_LINES': 150,
    # 转发记录的时间同时标上海和悉尼（[12-02 11:00 SHA | 14:00 SYD]），关掉就只标电脑本地时间
    'CUSTOMER_FORWARD_DUAL_TIME': True,
    # 应答方式：'ai' = 用 AI 按客户说的内容回一句（提示词在 prompts/客服应答.md）；
    #           'fixed' = 从 CUSTOMER_ACK_MESSAGES 里随机挑。AI 出错/超时会自动退回 fixed
    'CUSTOMER_ACK_MODE': 'ai',
    # 客服应答模型（配置页「客服应答模型」，v2026.12.5.1）：地址留空 = 用 Chat 模型的地址和 Key；
    # 模型名留空 = 用 Chat 模型（MODEL）。改完下一条消息就生效
    'CUSTOMER_ACK_BASE_URL': '',
    'CUSTOMER_ACK_API_KEY': '',
    'CUSTOMER_ACK_MODEL': '',
    # AI 应答最多等模型几秒（超时就用固定应答语，保证 25 秒内回）
    'CUSTOMER_ACK_AI_TIMEOUT_SECONDS': 6,
    # AI 模式下 AI 没响应（出错/超时/写太长）时发的固定回答；留空 = 用 CUSTOMER_ACK_MESSAGES 里随机一句
    'CUSTOMER_AI_FALLBACK_MESSAGE': '你好，在的',
    # 客户发的图片/表情先用识图模型（配置页「图片/表情包识别配置」）看懂意思，再让 AI 按意思回
    'CUSTOMER_MEDIA_VISION': True,
    'CUSTOMER_MEDIA_VISION_TIMEOUT_SECONDS': 12,
    # 客户发的是快递单图片或 PDF 文件时，只回这句
    'CUSTOMER_RECEIPT_REPLY': '收到，谢谢',
    # AI 模式：两次应答至少隔多少秒（客户每发一批消息都回一句，但不刷屏）
    'CUSTOMER_AI_ACK_MIN_GAP_SECONDS': 45,
    # fixed 模式：同一个客户多少分钟内只应答一次（避免每句话都回"请稍等"）
    'CUSTOMER_ACK_COOLDOWN_MINUTES': 30,
    # 真人刚在这个会话里回过消息，多少分钟内机器人不插嘴
    'CUSTOMER_HUMAN_ACTIVE_MINUTES': 30,
    # 客户停止输入多少秒后才处理（客户常把一句话拆成几段发）
    'CUSTOMER_MERGE_WAIT_SECONDS': 10,
    # 新会话扫描间隔（秒）。新客户的应答要算上这段发现时间，太长就保证不了 25 秒内回
    'DISCOVERY_SCAN_INTERVAL': 5,

    # ---- 群消息回复（配置页「群消息回复」）----
    # 群名前缀候选（配置页里可增删）
    'GROUP_PREFIX_OPTIONS': [],
    # 勾选中的前缀：群名以这些开头的群，客户说话后员工没回，机器人就回
    'GROUP_REPLY_PREFIXES': [],
    # 员工名单：他们在群里说话不算客户消息；他们回了，机器人就不回（值班同事、领导自动算员工）
    'GROUP_STAFF_LIST': [],
    # 机器人发出的文字里一律去掉这些表情（领导要求：「微笑」显得嘲讽客户）
    'BANNED_EMOJIS': ['[微笑]', '/::)', '🙂'],
    # 勾上后，群里的企业微信账号（名字后面带「@公司名」的）全部算员工，不用一个个填
    'GROUP_WECOM_AS_STAFF': False,
    # 客户在群里说话后等多少秒，这期间没有员工回复，机器人才回
    'GROUP_REPLY_WAIT_SECONDS': 30,
    # 员工在群里聊过之后多少分钟内，机器人不插嘴（说明有人在跟）
    'GROUP_STAFF_ACTIVE_MINUTES': 10,
    # 客户群里机器人多数时候不出声（v2026.12.5.1 用户要求）：客户看起来急了（催、问「人呢」、连发好几条），
    # 或者说完这么多分钟还没人理，机器人才回一句。不出声的消息照样转给值班同事
    'GROUP_QUIET_MINUTES': 10,
    # 客户群记忆（v2026.12.5.0，默认关；配置页「群消息回复」最下面打开）：客户群的聊天存下来、用 Chat 模型
    # 整理成档案，机器人代答、转给值班同事、专家都能参考。见 assistant/group_memory.py
    'GROUP_MEMORY_ENABLE': False,
    # 第一次补多少天的历史（0 = 全部，v2026.12.5.4 起默认）；按天补时最多读多少条
    'GROUP_MEMORY_BACKFILL_DAYS': 0,
    'GROUP_MEMORY_BACKFILL_MAX_ROWS': 5000,
    # 新消息攒够几条、群里安静几分钟才整理一次
    'GROUP_MEMORY_MIN_NEW': 5,
    'GROUP_MEMORY_QUIET_MINUTES': 10,
    # 每次交给模型的聊天最多多少字（本地小模型上下文有限）；模型最多等几秒
    'GROUP_MEMORY_CHUNK_CHARS': 5000,
    'GROUP_MEMORY_AI_TIMEOUT_SECONDS': 300,
    # 档案整理模型（配置页「档案整理模型」，v2026.12.5.1）：留空 = 用 Chat 模型
    'GROUP_MEMORY_BASE_URL': '',
    'GROUP_MEMORY_API_KEY': '',
    'GROUP_MEMORY_MODEL': '',
    # 机器人代答时带最近几句聊天
    'GROUP_MEMORY_CONTEXT_LINES': 20,
    # 档案「进行中的事」超过几天没动静就当办完了（读档案时去掉）；0 = 不去
    'GROUP_MEMORY_OPEN_DAYS': 14,
    # 全量整理（v2026.12.5.4 用户要求）：BACKFILL_DAYS = 0 表示有多早读多早，上限 FULL_MAX_ROWS 条/群
    'GROUP_MEMORY_FULL_MAX_ROWS': 200000,
    # 每整理完一段歇几秒；任何客户群刚有人说话（几秒内）先不整理，模型留给机器人回客户
    'GROUP_MEMORY_REST_SECONDS': 10,
    'GROUP_MEMORY_BUSY_PAUSE_SECONDS': 60,
    # 档案里每位客户的地址、电话各最多留几个（最近的）
    'GROUP_MEMORY_MAX_ADDRESSES': 5,
    # 任何群里自己人（工作同事、领导、值班同事、群员工名单）@机器人：交给专家或设提醒（v2026.12.4.3）
    'GROUP_AT_ENABLE': True,
    # 配置页「模型服务商」：服务商库（名字、地址、Key、模型列表），见 model_providers.py（v2026.12.4.7）
    'MODEL_PROVIDERS': [],
    # 陪聊的检索式记忆（Virtual Life 记忆库，vl_memory/，v2026.12.4.10，默认关）和它用的文本向量模型
    'VL_MEMORY_ENABLE': False,
    'VL_EMBED_BASE_URL': '',
    'VL_EMBED_API_KEY': '',
    'VL_EMBED_MODEL': '',
    # @之后等几秒再处理（他可能接着补发图片或话），以及带给专家的群聊天往前看多少分钟
    'GROUP_AT_WAIT_SECONDS': 8,
    'GROUP_AT_CONTEXT_MINUTES': 30,
    # （GROUP_AT_WAIT_SECONDS 从 v2026.12.4.5 起不用了）他 @ 完常常接着引用图片（实测隔了 20 秒）：
    # 等到他停下 GROUP_AT_QUIET_SECONDS 秒没再发才交给专家，从 @ 算起最多等 GROUP_AT_FOLLOW_MAX_SECONDS 秒
    'GROUP_AT_QUIET_SECONDS': 25,
    'GROUP_AT_FOLLOW_MAX_SECONDS': 90,
    # 聊天不够这么多条时往前补；图片/文件往前看几小时（「上面两张」常常是一个多小时前发的）
    'GROUP_AT_MIN_LINES': 20,
    'GROUP_AT_MEDIA_HOURS': 24,
    # 带给专家的图片/文件最多几个（他引用的最先，然后最新的）
    'GROUP_AT_MAX_MEDIA': 9,
    # 交给专家的图片本机只有缩略图时，点开原图（会动微信界面），每次最多点几张；0 = 不点
    'GROUP_AT_ORIGINAL_MAX': 5,
    # 员工群（内部讨论/学习群）：每条消息都存进公司资料；不 @ 的消息攒一批交给专家，需要才回（v2026.12.4.4）
    'EMPLOYEE_GROUP_LIST': [],
    # 群里停下多少秒没人说话就把这批交给专家；最多攒多少分钟
    'EMPLOYEE_GROUP_WAIT_SECONDS': 60,
    'EMPLOYEE_GROUP_MAX_WAIT_MINUTES': 5,

    # ---- 这套程序管哪个微信号（电脑上开多个个人微信时必填）----
    # 填微信昵称、wxid 或账号目录名都行；只开一个微信时可以留空。配置页「微信账号」里可以直接选
    'WECHAT_ACCOUNT': '',

    # ---- 个人微信操作的拟人节奏（防风控，wxbot.py 启动时读取，改完重启机器人生效）----
    # balanced（默认，鼠标平滑弧线、随机落点，每条消息比 fast 多约 0.4 秒）
    # fast（最快，光标近乎瞬移）/ natural（更慢更像人）/ calm（最保守，适合长时间挂机）/ off（关掉）
    'WECHAT_RHYTHM': 'balanced',

    # ---- 企业微信（截图 + 本地 OCR 控制企业微信 PC 端，见 drivers/wecom_driver.py）----
    # 总开关。打开后机器人轮询企业微信（运行中切换几秒内生效）。需要 pip install rapidocr onnxruntime
    'WECOM_ENABLE': False,
    # 企业微信里要自动应答的外部客户群：群名以这些开头（如 ['EWE']）
    'WECOM_GROUP_PREFIXES': [],
    # 企业微信群里的员工名单（他们说话不算客户；名字带「@公司名」后缀的自动算员工）
    'WECOM_STAFF_LIST': [],
    # 客户群消息机器人回复后，整理好转给谁：'wechat' = 个人微信的值班同事（CUSTOMER_FORWARD_TARGET）；
    # 'wecom' = 企业微信里的 WECOM_FORWARD_TARGET（人或群）；'' = 不转
    'WECOM_FORWARD_CHANNEL': 'wechat',
    'WECOM_FORWARD_TARGET': '',
    # 多少秒看一次企业微信（红点检测只要几毫秒，OCR 只在有变化时才跑）
    'WECOM_POLL_SECONDS': 3,
    # True = 用企业微信的「@ 成员」弹窗真 @（还没实机验证）；False = 在文字前写「@名字」
    'WECOM_REAL_AT': False,

    # ---- 领导任务 ----
    # 领导停止输入多少秒后才开始干活（领导常连发几条指示 + 转发订单）
    'LEADER_MERGE_WAIT_SECONDS': 20,
    # 领导这批消息全是「#编号 回复」（转给客户的答复）时，只等这么久，尽快转出去
    'RELAY_WAIT_SECONDS': 3,
    # 智能体用的模型，留空 = 用 Chat 模型（MODEL）。必须支持 tool calling（function calling）
    'AGENT_MODEL': '',
    # 智能体一次任务最多调用多少轮工具
    'AGENT_MAX_STEPS': 12,
    # 智能体记住和每位领导最近多少轮对话
    'AGENT_HISTORY_TURNS': 10,
    # 发给第三方（领导以外的人）之前必须先得到领导确认
    'AGENT_CONFIRM_BEFORE_SEND_OTHERS': True,

    # ---- WorkBuddy（腾讯 codebuddy 命令行）：做 PPT、图片、复杂文件处理等重型任务 ----
    # 需要先安装并登录：npm install -g @tencent-ai/codebuddy-code，再运行一次 codebuddy 登录
    'WORKBUDDY_ENABLE': False,
    # codebuddy 命令或完整路径，留空自动查找
    'WORKBUDDY_COMMAND': '',
    # 用哪个模型，留空 = WorkBuddy 默认。可选值见 codebuddy --help 里的 --model
    'WORKBUDDY_MODEL': '',
    # 思考深度，留空 = WorkBuddy 默认。minimal / low / medium / high / xhigh / max
    'WORKBUDDY_EFFORT': '',
    # 每个专家单独的模型 / 思考深度（{专家英文名: 值}），没写的用上面两项（配置页 WorkBuddy 专家里选）
    'WORKBUDDY_EXPERT_MODELS': {},
    'WORKBUDDY_EXPERT_EFFORTS': {},
    # 一个任务最长多少秒，超时强制停止
    'WORKBUDDY_TIMEOUT_SECONDS': 900,
    # 放行给 WorkBuddy 的工具（只能读写自己任务目录里的文件）。
    # 加上 Bash 它才能运行程序（比如用 Python 生成 PPT），等于允许它在电脑上执行任意命令，请自己权衡。
    'WORKBUDDY_ALLOWED_TOOLS': ['Read', 'Write', 'Edit', 'Glob', 'Grep'],
    # True = 跳过所有确认（--dangerously-skip-permissions），它能随意读写文件、执行命令、上网。
    # 只在你清楚风险、且任务内容可信时打开
    'WORKBUDDY_SKIP_PERMISSIONS': False,
    # 允许专家在后台调用的 MCP 插件（名字 = 报错里 mcp__名字__工具 中间那段，如 google-drive）。
    # 只放行这些插件的工具（DeferExecuteTool(mcp__名字__*)），其它插件仍然拒绝；空 = 都不放行
    'WORKBUDDY_MCP_ALLOW': [],
    # WorkBuddy 里召唤过的专家：配置页「WorkBuddy 专家」勾选（存英文名，比如 order-clerk = 跟单文员）
    'WORKBUDDY_EXPERTS': [],
    # 默认专家（英文名），留空 = 普通 WorkBuddy
    'WORKBUDDY_DEFAULT_EXPERT': '',
    # 工作同事：他们私聊机器人说的话直接交给 WorkBuddy 专家（配置页「WorkBuddy 专家」里加）
    'WORK_COLLEAGUE_LIST': [],
    # 工作同事停下多少秒没再发，才把这几条合在一起交给专家（等他说完）。
    # WORK_COLLEAGUE_WAIT 按人单独设 {'小李': 8}，没设的人用 COLLEAGUE_MERGE_WAIT_SECONDS（配置页 WorkBuddy 专家里改）
    'COLLEAGUE_MERGE_WAIT_SECONDS': 20,
    'WORK_COLLEAGUE_WAIT': {},
    # 定时任务（提醒自己 / 定时发消息）：机器人没开着错过了，晚这么多分钟以内照发，再晚就告诉设的人
    'SCHEDULE_LATE_GRACE_MINUTES': 30,
    # 同事的任务这么多秒内做完就直接回结果；超过了才从 COLLEAGUE_ACK_MESSAGES 里随机挑一句先回（留空 = 不回）
    # 2026-12-05 用户要求从 15 改 40、配置页可改；0 = 从不先回「稍等」。旧键 COLLEAGUE_ACK_DELAY_SECONDS（15）
    # 已写进各人 config.py，所以换新键名
    'COLLEAGUE_ACK_AFTER_SECONDS': 40,
    # 同事的记事本附进任务时最多带多少字（超过只带最新的，告诉专家全文在 记事本.md）
    'COLLEAGUE_NOTEBOOK_INLINE_CHARS': 4000,
    'COLLEAGUE_ACK_MESSAGES': ['好的，稍等', '收到，稍等一下', '稍等，我看看', '好，马上'],
    # WorkBuddy 数据目录，留空 = C:\Users\<你>\.workbuddy
    'WORKBUDDY_HOME': '',

    # ---- 回复节奏 ----
    # 同事答复转给客户前随机等多久（秒）。同事是真人，本来就花了时间打字，只停一下（v2026.12.4.1）。
    # 换了新键名：旧的 REPLY_DELAY_*（3~10 秒 + 打字时间）配置页已写进各人的 config.py，不再使用
    'RELAY_DELAY_MIN_SECONDS': 1,
    'RELAY_DELAY_MAX_SECONDS': 3,
    # 旧键（已不用，留着免得旧代码/测试读不到）
    'REPLY_DELAY_MIN_SECONDS': 3,
    'REPLY_DELAY_MAX_SECONDS': 10,

    # ---- 文件 ----
    # 智能体的工作目录：模板库、生成的表格、日程文件都在这里
    'ASSISTANT_WORK_DIR': 'workspace',
}

_getter = None
_overrides = {}


def parse_config_value(value_str):
    """解析 config.py 里一行「KEY = 值」的值部分，容忍行尾注释。

    例：  "True   # 总开关"         -> True
          "'王总'  # 同事备注"      -> '王总'
          "['a', '#b']  # 名单"     -> ['a', '#b']（引号里的 # 不算注释）
    解析不了返回 (False, None)，否则 (True, 值)。
    """
    import ast
    text = (value_str or '').strip()
    candidates = [text]
    # 从左往右在每个 # 处截断试一次：引号里的 # 截了会解析失败，自然被跳过
    for i, ch in enumerate(text):
        if ch == '#':
            candidates.append(text[:i].strip())
    for cand in candidates:
        if not cand:
            continue
        low = cand.lower()
        if low in ('true', 'false'):
            return True, low == 'true'
        try:
            return True, ast.literal_eval(cand)
        except Exception:
            continue
    return False, None


def configure(getter=None, overrides=None):
    """getter(key, default) -> value；overrides 优先（测试用）。"""
    global _getter, _overrides
    _getter = getter
    _overrides = dict(overrides or {})


def get(key, default=None):
    if default is None:
        default = DEFAULTS.get(key)
    if key in _overrides:
        return _overrides[key]
    if _getter is not None:
        try:
            return _getter(key, default)
        except Exception:
            return default
    try:
        import config  # noqa: WPS433
        return getattr(config, key, default)
    except Exception:
        return default


def get_list(key):
    v = get(key)
    if isinstance(v, str):
        return [s.strip() for s in v.replace('，', ',').split(',') if s.strip()]
    return list(v or [])


def get_float(key):
    try:
        return float(get(key))
    except (TypeError, ValueError):
        return float(DEFAULTS[key])


def work_dir(*parts):
    base = get('ASSISTANT_WORK_DIR') or 'workspace'
    if not os.path.isabs(base):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        base = os.path.join(root, base)
    path = os.path.join(base, *parts)
    os.makedirs(path, exist_ok=True)
    return path
