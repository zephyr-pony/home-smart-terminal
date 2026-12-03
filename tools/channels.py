"""通用通道：读文件、查环境、跑代码、搜网页、技能、子任务、思考开关。"""

from agent import untrusted

from .common import _build


def get_file_tools():
    """读取/处理这一轮上传的文件，外加一份「这台机器有什么工具」的清单（D62）。

    为什么不内置「转格式」「改列宽」「两列相乘」这类工具：每个需求都加一个，
    工具的数量会跟着用户的想象无限长。这里只给三样通用的东西：
    - file_read：把文件内容变成模型能读的文本；
    - find_tools：查这台机器装了哪些命令行工具和 Python 包；
    - run_python：一段 Python，模型自己 import / 调 soffice / 算东西，
      产出新文件后自动成为这一步的打印文件。
    具体用什么库、走哪条命令，由模型自己看着办。
    """
    from adapters import documents

    return [
        _build(
            name="file_read",
            description=(
                "读取用户上传文件的内容。表格返回工作表名、行列数和前 40 行"
                "（带列字母，如 A=项目、B=一月），PDF 返回正文，Word 返回文字。"
                "用户问文件里有什么、要按列运算或改版式之前，先调用它。"
                "只认这一轮上传的附件；服务器上已有的文件（比如 run_python 以前生成的）"
                "用 run_shell 的 ls/cat 或 run_python 去读。"
            ),
            properties={},
            required=[],
            execute=lambda **kwargs: "这一轮没有附带文件。",
        ),
        _build(
            name="find_tools",
            description=(
                "查这台服务器上装了哪些命令行工具和 Python 包（如 soffice、pdftotext、"
                "gs、openpyxl）。做格式转换、拆合 PDF、算数、画图之前先查一下，"
                "按查到的能力自己选，不要凭印象假设某个工具存在。"
            ),
            properties={
                "query": {
                    "type": "string",
                    "description": "关键词，如 'pdf'、'office'、'image'；不传列全部",
                },
            },
            required=[],
            execute=lambda **kwargs: documents.inventory(kwargs.get("query")),
        ),
        _build(
            name="run_python",
            description=(
                "跑一段 Python：处理附件、批量改文件、算复杂的东西、画图表，"
                "或者从零生成一个文件，产出物自动成为这一轮的打印文件。"
                "输入路径在环境变量 XIAOMA_IN（没有附件时为空字符串），把结果存到 "
                "环境变量 XIAOMA_OUT 指向的**文件路径**（它不是一个目录，直接 "
                "wb.save(os.environ['XIAOMA_OUT']) 就行）；运行完这个文件自动成为"
                "这一步的打印文件。XIAOMA_IN 始终是用户上传的原件，不会因为上一步"
                "的产物而改变。"
                "可以用容器里已装的库和命令行（先 find_tools 查），也可以用 subprocess "
                "调 soffice 转格式。能联网（和 web_fetch 同一个出口，容器直连），"
                "偶尔取个小接口没问题，别下大文件——容易超时。"
                "用户只是问内容时用 file_read 就够，不必跑代码。"
            ),
            properties={
                "code": {
                    "type": "string",
                    "description": "要执行的 Python 代码；读写 XIAOMA_IN / XIAOMA_OUT",
                },
                "output_name": {
                    "type": "string",
                    "description": (
                        "输出文件名（含扩展名，如 报价单_改.xlsx、结果.pdf）；"
                        "不传沿用输入文件的扩展名"
                    ),
                },
            },
            required=["code"],
            execute=lambda **kwargs: "这一轮没有附带文件。",
        ),
    ]


def get_capability_tools():
    """上网、装环境、跑命令：通用能力，不针对某个需求（D62）。

    用户的原话是「就像现在我跟你一样」——查资料、找工具、装环境、跑起来。
    这里只给通道，具体用哪个库、走哪条命令，由模型自己判断。
    """
    from adapters import shell as shell_mod
    from adapters import web

    def do_search(**kwargs):
        try:
            results = web.search(kwargs.get("query"), kwargs.get("n") or 5)
        except web.WebError as exc:
            return "错误：%s" % exc
        return untrusted.wrap(web.format_results(results))

    def do_fetch(**kwargs):
        try:
            return untrusted.wrap(web.fetch(kwargs.get("url")))
        except web.WebError as exc:
            return "错误：%s" % exc

    def do_shell(**kwargs):
        try:
            result = shell_mod.run(kwargs.get("command"), kwargs.get("timeout"))
        except shell_mod.ShellError as exc:
            return "错误：%s" % exc
        return shell_mod.format_result(result)

    return [
        _build(
            name="web_search",
            description=(
                "上网搜。凡是你不确定、或者答案会随时间变的事——放假安排、政策通知、"
                "新闻、价格、赛事、产品参数、某个人的近况——先搜一次再回答："
                "不要凭训练时的印象编，也不要直接回「查不到」。"
                "搜索结果只有摘要，细节不够就 web_fetch 打开原文（政府/公司公告类尤其要看原文）。"
                "家里的事（记忆、物品、任务、设备）不在这里搜；纯闲聊也不必搜。"
                "支持 site: 限定站点，如 site:gov.cn、site:github.com、site:pypi.org。"
            ),
            properties={
                "query": {"type": "string", "description": "搜索词"},
                "n": {"type": "integer", "description": "返回几条，默认 5，最多 10"},
            },
            required=["query"],
            execute=do_search,
        ),
        _build(
            name="web_fetch",
            description=(
                "打开一个网页，返回去掉标签的正文（最多约 6000 字）。"
                "搜索结果摘要说不清时用它看原文，尤其是政府通知、公告、文档、README、报错页。"
                "只支持 http/https，不抓内网地址；**不要拿它打开搜索引擎结果页**"
                "（Google/百度/必应的结果页要 JS，抓回来是空的），搜索用 web_search。"
            ),
            properties={
                "url": {"type": "string", "description": "http/https 地址"},
            },
            required=["url"],
            execute=do_fetch,
        ),
        _build(
            name="run_shell",
            description=(
                "在服务器（Linux 容器）里执行 shell 命令，用来装环境和跑现成的工具。"
                "工作目录 /data/work 会保留；pip install --user 装到 /data/home，重启还在。"
                "当前用户不是 root，装不了 apt 系统包；缺系统包时如实告诉用户。"
                "默认 90 秒超时；下载、编译这种慢活拆小一点或显式传 timeout。"
            ),
            properties={
                "command": {"type": "string", "description": "要执行的命令"},
                "timeout": {
                    "type": "integer",
                    "description": "超时秒数，默认 90，最大 600",
                },
            },
            required=["command"],
            execute=do_shell,
        ),
    ]


def get_skill_tools(skills):
    """技能包：先看清单，需要时加载完整步骤（D89）。

    技能只讲流程，不给权限：脚本照样用 run_python 跑（降权通道，D86），
    上网还是 web_search / web_fetch。没装技能就不注册这两个工具。
    """
    from agent import skills as skills_mod

    def do_list(**kwargs):
        return skills_mod.format_list(skills)

    def do_load(**kwargs):
        name = str(kwargs.get("name") or "").strip()
        if not name:
            return "要加载哪个技能？先调 skill_list 看名字。"
        return skills_mod.load(skills, name)

    return [
        _build(
            name="skill_list",
            description=(
                "列出装好的技能（名字 + 一句话）。"
                "技能是本机预置的工作流程说明，专门应付「整理表格」「汇总几处资料」"
                "这类多步活；不确定有没有对应技能时先看一眼。这只是清单，不含步骤。"
            ),
            properties={},
            required=[],
            execute=do_list,
        ),
        _build(
            name="skill_load",
            description=(
                "加载一个技能的完整步骤（正文 + 目录里的脚本清单）。"
                "技能不给你额外权限：要跑代码仍然用 run_python，要上网仍然用 web_search。"
                "名字从 skill_list 里取；同一轮里加载一次就够，别重复加载。"
            ),
            properties={
                "name": {"type": "string", "description": "技能名，和 skill_list 里的写法一致"},
            },
            required=["name"],
            execute=do_load,
        ),
    ]


def get_agent_tool(runner):
    """把活交给只读子任务（D89）。runner(task, purpose) → 结论文字。

    只给网页和 CLI：子任务要几十秒，语音里这个空档用户听不到任何声音。
    """
    def do_spawn(**kwargs):
        task = str(kwargs.get("task") or "").strip()
        if not task:
            return "错误：要交给子任务的事情没写清楚。"
        purpose = str(kwargs.get("purpose") or "research").strip().lower()
        if purpose not in ("research", "compute"):
            purpose = "research"
        return runner(task, purpose)

    return _build(
        name="spawn_agent",
        description=(
            "把「要多步查证、但不需要写任何东西」的活交给一个只读子助手，它跑完只回结论。"
            "要搜两轮以上、或者要打开两个以上网页/翻好几条记录才能拼出答案时用它，"
            "别在主对话里自己一轮轮搜——主对话每一步都要用户等，搜几次就绕晕了。"
            "适合：多来源比对、要跑代码算或整理、跨好几条记忆/任务汇总。"
            "不适合：一句话能答的、一条查询就够的、任何写入（它不能记东西、加任务、"
            "改事实、打印、控制设备）。它会慢几十秒，用户等着听结果时别用。"
        ),
        properties={
            "task": {
                "type": "string",
                "description": "要它查清楚的问题：目标、判断标准、要它带回什么",
            },
            "purpose": {
                "type": "string",
                "enum": ["research", "compute"],
                "description": "research=查资料；compute=跑代码算或整理",
            },
        },
        required=["task"],
        execute=do_spawn,
    )


def get_thinking_tool():
    """让模型自己决定要不要开思考（D63）。默认关，省下语音场景的几秒。

    真正切换在 assistant 的 agent loop 里；这个 execute 只是兜底。
    """
    return _build(
        name="set_thinking",
        description=(
            "打开/关闭深度思考。问题需要多步推理、写代码、算表格、"
            "比较方案或拿不准时，先调用 set_thinking(true) 再动手；"
            "带附件要改文件、要打印、算法不止一步时，第一步就该开。"
            "闲聊、查一条记录、时间天气这类不必开，直接回答。"
            "开启后本轮后续步骤会慢几秒。"
        ),
        properties={
            "enabled": {
                "type": "boolean",
                "description": "true 打开，false 关闭",
            },
            "why": {
                "type": "string",
                "description": "为什么需要/不需要，一句话",
            },
        },
        required=["enabled"],
        execute=lambda **kwargs: "思考开关由编排层处理。",
    )
