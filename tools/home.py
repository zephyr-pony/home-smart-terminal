"""家里的东西：Home Assistant 设备、天气、摄像头、打印机。"""

from .common import _build


def get_weather_tool(weather):
    """天气工具：实时 + 未来几天，位置缺省用家庭所在城市。"""
    return _build(
        name="weather_query",
        description=(
            "查天气。scope 决定范围："
            "now=此刻实时（气温、体感、风向风力、湿度、能见度、气压等）；"
            "today=今天一整天（最高最低温、白天夜间天气、紫外线、日出日落）；"
            "forecast=未来几天，不含今天（days 指定天数，默认 3）；"
            "不传 scope 则三段都给。"
            "用户问「现在」用 now，问「今天/穿什么/要不要带伞」用 today，问「明天/这周」用 forecast。"
            "location 不传就查家里所在城市（优先取 facts 里「家 / 所在城市」，其次配置的默认城市）；"
            "家里城市还不知道时会让你问用户在哪个城市，别猜一个城市去查。"
        ),
        properties={
            "location": {
                "type": "string",
                "description": "城市名，如'烟台'；不传则查家里所在城市",
            },
            "scope": {
                "type": "string",
                "enum": ["now", "today", "forecast", "all"],
                "description": "查询范围：now=此刻 / today=今天 / forecast=未来几天 / all=全部",
            },
            "days": {
                "type": "integer",
                "description": "scope=forecast 时的天数，默认 3",
            },
        },
        required=[],
        execute=lambda location="", scope="all", days=3: weather.query(
            location, scope, days
        ),
    )


def get_home_tools(home):
    """智能设备查询（Home Assistant / 米家）。

    一次调用就同时给「有没有这台设备」和「它现在什么状态」——语音链路里每次
    多一个工具调用就多跑一轮 LLM（约 2 秒），拆成 search + status 会翻倍。
    """

    def query(keyword=""):
        return home.query(keyword)

    tools = [
        _build(
            name="home_query",
            description=(
                "查家里的智能设备状态（灯、空调、净水器滤芯、摄像头……）。"
                "用户问'客厅的灯开着吗''空调设的多少度''净水器滤芯还剩多少'时用。"
                "keyword 用设备名或房间名，如'客厅灯''净水器'；留空列出全部设备。"
                "这个工具只能查，不能操作设备。"
            ),
            properties={
                "keyword": {
                    "type": "string",
                    "description": "设备名或房间名，如 '客厅灯'、'净水器'；留空列出全部",
                },
            },
            required=[],
            execute=query,
        ),
    ]

    if getattr(home, "control_enabled", False):
        def control(device, action, value=None):
            return home.control(device, action, value)

        tools.append(_build(
            name="home_control",
            description=(
                "操作家里的智能设备（开/关灯、开关空调、调温度、开关窗帘、扫地机清扫或回充）。"
                "device 用设备名或 entity_id，如'客厅灯'。"
                "action 取值：on（开）/ off（关）/ set_temperature（调温度，配 value=摄氏度）/ "
                "set_brightness（调亮度，配 value=百分比）/ open / close / start / stop / dock。"
                "门锁、燃气、热水器这类**不支持**，要如实告诉用户去米家 App 操作。"
                "同名设备有多个时工具会返回候选，需要反问用户要哪一个。"
            ),
            properties={
                "device": {"type": "string", "description": "设备名或 entity_id，如 '客厅灯'"},
                "action": {
                    "type": "string",
                    "description": "on / off / set_temperature / set_brightness / open / close / start / stop / dock",
                },
                "value": {
                    "type": "number",
                    "description": "set_temperature 是摄氏度，set_brightness 是百分比；其它动作可省略",
                },
            },
            required=["device", "action"],
            execute=control,
        ))

    return tools


def get_camera_tool():
    """看一眼前方：拍照这一动作在设备端，服务端只负责说「要看」。

    真正的照片走设备那条链（自建 `/xiaozhi/v1` 的 MCP 透传，或 `/v1` 的 tool_calls）：
    我们把调用转成工具调用，设备拍完直接播报画面描述。
    这里留的 execute 只服务于没有摄像头的入口（CLI / 网页），说明看不了就行，
    免得模型编一段「我看到……」出来。
    """
    def look(question=""):
        return "这个入口没有摄像头，看不到画面。"

    return _build(
        name="camera_look",
        description=(
            "看一眼前方：让客厅终端拍一张照片，再看画面回答。"
            "用户说'看看''这是什么''桌上有什么''冰箱里还有牛奶吗'这类需要看的时候用它。"
            "只有用户明确要看某个东西时才调用，打招呼、闲聊、问时间都不要拍照。"
            "决定要看就直接调用，不要先说话——话一出口就播出去了，收不回来。"
            "参数 question 写清楚要在画面里确认什么；画面描述会直接念给用户听。"
            "只回答这张照片里看得到的：背后、别的房间、照片外的东西都说看不到，不要顺着猜。"
        ),
        properties={
            "question": {
                "type": "string",
                "description": "要在画面里确认什么，例如 '桌上有什么'、'这个是不是牛奶'",
            },
        },
        required=["question"],
        execute=look,
    )


def get_printer_tool():
    """打印这一轮用户上传的文件（有打印机时把 schema 给模型）。

    真正的出纸要等用户确认，由 assistant 拦截后走 ConfirmationManager；
    这里的 execute 只是兜底，防止模型在没有文件时调用。
    """
    return _build(
        name="printer_print",
        description=(
            "打印用户上传的文件（PDF / 图片 / 文本 / Office）。"
            "这一轮有附件，或者刚上传/处理过、还在有效期（默认 24 小时）时可用；"
            "打印前系统会自动向用户确认，调用后不用再问。"
            "不知道文件里是什么就先调 file_read；要改内容或排版就先调 run_python，"
            "它产出的新文件才是这一步要打印的文件。不要编造文件里写了什么。"
        ),
        properties={
            "copies": {
                "type": "integer",
                "description": "打印几份，默认 1",
            },
            "pages": {
                "type": "string",
                "description": "页码范围，如 '1-3,5'；不传打印全部页",
            },
        },
        required=[],
        execute=lambda **kwargs: "这一轮没有附带文件，无法打印。",
    )
