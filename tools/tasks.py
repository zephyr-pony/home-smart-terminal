"""任务与提醒工具：账单、日程、自定义（含周期）。"""

from agent import wording

from .common import _build, _clamp_int


def _recur_label(task):
    """周期的人话标签：每天 / 每周三 / 每月5号。"""
    return wording.recur_label(task.get("recur"), task.get("due_at"))


def _fmt_tasks(tasks):
    if not tasks:
        return "（暂无任务）"
    lines = []
    for task in tasks:
        due = task.get("due_at") or "未定"
        label = _recur_label(task)
        head = f"- [{task['id']}] {task['title']}：{due}"
        if label:
            head += "，%s" % label
        lines.append(f"{head}（{task['status']}）")
    return "\n".join(lines)


def get_task_tools(tasks, proposals=None):
    """任务与提醒工具：账单/日程/自定义提醒（支持每天/每周/每月）。"""
    def add_task(title, due_at=None, type="custom", recur="", mode="timely"):
        if proposals is not None:
            return proposals.add_task(title, due_at, type, recur=recur, mode=mode)
        try:
            task = tasks.add(title, due_at, type, recur=recur, mode=mode)
        except ValueError as exc:
            return f"无法创建任务：{exc}"
        label = _recur_label(task)
        when = task["due_at"] or "未定"
        return (
            f"已创建任务 #{task['id']}：{task['title']}，"
            f"时间 {when}" + (f"（{label}）" if label else "")
        )

    def complete_task(task_id):
        task_id = _clamp_int(task_id, 0, 0, 10 ** 9)
        if not task_id:
            return "任务 ID 无效"
        if tasks.complete(task_id):
            task = tasks.get(task_id)
            if task and task.get("recur"):
                return "任务 #%d 这次记下了，下次 %s（%s）" % (
                    task_id, task.get("due_at") or "未定", _recur_label(task),
                )
            return f"任务 #{task_id} 已完成"
        return f"没有找到未完成的任务 #{task_id}"

    def update_task(task_id, title=None, due_at=None, type=None, mode=None):
        task_id = _clamp_int(task_id, 0, 0, 10 ** 9)
        if not task_id:
            return "任务 ID 无效"
        if title is None and due_at is None and type is None and mode is None:
            return "没有要修改的内容"
        try:
            changed = tasks.update(
                task_id, title=title, due_at=due_at, type=type, mode=mode,
            )
        except ValueError as exc:
            return f"无法修改任务：{exc}"
        if not changed:
            return f"没有找到任务 #{task_id}"
        parts = []
        if title is not None:
            parts.append(f"标题「{title}」")
        if due_at is not None:
            parts.append(f"时间 {due_at or '清空'}")
        if type is not None:
            parts.append(f"类型 {type}")
        if mode is not None:
            parts.append("聊天时提" if mode == "soft" else "准点提醒")
        return f"任务 #{task_id} 已更新：{'，'.join(parts)}"

    def cancel_task(task_id):
        task_id = _clamp_int(task_id, 0, 0, 10 ** 9)
        if not task_id:
            return "任务 ID 无效"
        if tasks.cancel(task_id):
            return f"任务 #{task_id} 已取消"
        return f"没有找到可取消的任务 #{task_id}"

    def postpone_task(task_id, days=None, due_at=None):
        task_id = _clamp_int(task_id, 0, 0, 10 ** 9)
        if not task_id:
            return "任务 ID 无效"
        try:
            if due_at:
                task = tasks.postpone(task_id, due_at=due_at)
            else:
                days = _clamp_int(1 if days is None else days, 1, 1, 180)
                task = tasks.postpone(task_id, days=days)
        except ValueError as exc:
            return f"无法延期：{exc}"
        if task is None:
            return f"没有找到可延期的任务 #{task_id}"
        return "任务 #%d 已改到 %s" % (task_id, task.get("due_at") or "未定")

    return [
        _build(
            name="task_add",
            description=(
                "创建账单、日程或自定义提醒。用户说'明天交电费''下周三开会'"
                "'提醒我周五取快递'时调用。due_at 转成 YYYY-MM-DD 或 "
                "YYYY-MM-DDTHH:MM。周期提醒（'每天八点吃药''每周三下午三点开会'"
                "'每月1号交房租'）把 recur 设为 daily/weekly/monthly。"
                "mode 决定什么时候提：吃药、出门、开会这种错过就没用的用 timely"
                "（准点提醒，默认）；牛奶过期、取快递、交水电费这种当天提一句就行的用 "
                "soft（聊天时顺口带一句，到晚上还没机会说才准点提醒一次）。"
                "用户说'不用准点提醒''到时候聊天里提一下'就传 soft。"
                "同名又还没办完的（比如隔两天又说一次'交电费'）会先问一句"
                "「改原来那条，还是另记一条」，回答之后才动，不会直接新建一条。"
            ),
            properties={
                "type": {
                    "type": "string",
                    "enum": ["bill", "schedule", "custom"],
                    "description": "bill 账单 / schedule 日程 / custom 自定义提醒",
                },
                "title": {"type": "string", "description": "任务标题，如 '交电费'"},
                "due_at": {
                    "type": "string",
                    "description": "下一次提醒时间，YYYY-MM-DD 或 YYYY-MM-DDTHH:MM",
                },
                "recur": {
                    "type": "string",
                    "enum": ["daily", "weekly", "monthly"],
                    "description": "周期：每天/每周/每月；一次性任务不要传",
                },
                "mode": {
                    "type": "string",
                    "enum": ["timely", "soft"],
                    "description": (
                        "timely 准点提醒（默认，适合吃药/出门/开会）；"
                        "soft 聊天时顺口带一句（适合过期、取快递这类当天提就行的事）"
                    ),
                },
            },
            required=["title"],
            execute=add_task,
        ),
        _build(
            name="task_list",
            description=(
                "列出任务/日程。用户问'我有哪些提醒''还有什么没做''这周有什么安排'"
                "'周五有什么事''最近要交什么钱'时调用；status 可筛 pending/reminded/"
                "done/cancelled，不传就全列。"
            ),
            properties={
                "status": {
                    "type": "string",
                    "enum": ["pending", "reminded", "done", "cancelled"],
                    "description": "按状态筛选，不传则全部",
                },
            },
            required=[],
            execute=lambda status=None: _fmt_tasks(tasks.list_all(status)),
        ),
        _build(
            name="task_complete",
            description="把任务标记为完成。用户说'电费交了''会议开完了'时调用。",
            properties={
                "task_id": {"type": "integer", "description": "任务 ID"},
            },
            required=["task_id"],
            execute=complete_task,
        ),
        _build(
            name="task_update",
            description=(
                "修改已存在的任务。用户说'取快递改到明天''那个提醒换个名字'"
                "'把电费改成账单''这个不用准点提醒'时调用。先用 task_list 拿到 task_id。"
                "due_at 转成 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM。"
            ),
            properties={
                "task_id": {"type": "integer", "description": "任务 ID"},
                "title": {"type": "string", "description": "新标题，不改则省略"},
                "due_at": {
                    "type": "string",
                    "description": "新时间，YYYY-MM-DD 或 YYYY-MM-DDTHH:MM；只改时间才传",
                },
                "type": {
                    "type": "string",
                    "enum": ["bill", "schedule", "custom"],
                    "description": "新类型，不改则省略",
                },
                "mode": {
                    "type": "string",
                    "enum": ["timely", "soft"],
                    "description": (
                        "改成准点提醒用 timely，改成聊天时顺口提用 soft；不改则省略"
                    ),
                },
            },
            required=["task_id"],
            execute=update_task,
        ),
        _build(
            name="task_cancel",
            description="取消任务（不删除记录）。用户说'这个提醒不用了''取消下周的会议'时调用。",
            properties={
                "task_id": {"type": "integer", "description": "任务 ID"},
            },
            required=["task_id"],
            execute=cancel_task,
        ),
        _build(
            name="task_postpone",
            description=(
                "把任务往后顺延。用户说'这个提醒明天再说''三天后再提醒我'"
                "'下周一再提醒'时调用，先用 task_list 拿到 task_id。"
                "days 可以省略：系统会按用户原话换算成天数。"
            ),
            properties={
                "task_id": {"type": "integer", "description": "任务 ID"},
                "due_at": {
                    "type": "string",
                    "description": "改到哪一天，YYYY-MM-DD（可省略，系统按原话换算）",
                },
                "days": {
                    "type": "integer",
                    "description": "没有具体日期时顺延几天（可省略，默认 1）",
                },
            },
            required=["task_id"],
            execute=postpone_task,
        ),
    ]
