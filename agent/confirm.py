"""高风险动作确认：删除等操作先请求确认，确认后才执行。"""
from agent import wording
from config import PENDING_ACTION_TTL_SECONDS
from domain.store import normalize_text

YES_WORDS = ("确认", "确定", "是的", "是", "好的", "好", "可以", "删除", "删掉", "执行", "嗯", "行")
NO_WORDS = ("取消", "不要", "不用", "别", "算了", "先不", "停止", "不")

# 弱模型模式下需要先确认的写操作（都是会落库、可能触发提醒的动作）
WRITE_ACTIONS = ("memory_store", "item_add", "task_add", "fact_store")
_WRITE_DOMAINS = {
    "memory_store": "memory",
    "item_add": "items",
    "task_add": "tasks",
    "fact_store": "facts",
}
# 只确认任务时的子集：误提醒的代价最高，物品/记忆写错还能当场查出来
_TASK_ONLY = ("task_add",)

_OFF_VALUES = ("", "0", "off", "false", "no", "none", "关闭")
_ALL_VALUES = ("1", "on", "true", "yes", "all", "全部")


def parse_confirm_actions(value):
    """把 CONFIRM_WRITE_ACTIONS 的配置值解析成需要确认的工具名集合。

    支持 0/off、1/all、tasks，以及逗号分隔的显式列表（如 memory_store,item_add）。
    """
    raw = str(value or "").strip().lower()
    if raw in _OFF_VALUES:
        return frozenset()
    if raw in _ALL_VALUES:
        return frozenset(WRITE_ACTIONS)
    if raw in ("task", "tasks", "任务"):
        return frozenset(_TASK_ONLY)
    wanted = [item.strip() for item in raw.split(",") if item.strip()]
    return frozenset(name for name in wanted if name in WRITE_ACTIONS)


class ConfirmationRequired(Exception):
    """Agent loop 遇到高风险工具时抛出，由 Assistant 转成确认问题。"""

    def __init__(self, reply, pending_action):
        super().__init__(reply)
        self.reply = reply
        self.pending_action = pending_action


class ConfirmationManager:
    def __init__(self, store, memory, items, ttl_seconds=PENDING_ACTION_TTL_SECONDS,
                 tool_runner=None, print_runner=None, tasks=None):
        self.store = store
        self.memory = memory
        self.items = items
        self.tasks = tasks
        self.ttl_seconds = ttl_seconds
        # 写操作确认需要回放工具调用；由 Assistant 注入，避免 agent 层依赖 tools
        self.tool_runner = tool_runner
        # 打印确认后真正出纸；同样由 Assistant 注入，agent 层不 import 设备适配器
        self.print_runner = print_runner

    def get_pending(self, conversation_id):
        pending = self.store.get_pending(conversation_id)
        if pending and pending.get("missing_slot") == "confirm":
            return pending
        return None

    def request(self, conversation_id, action_type, action_payload,
                question, original_text=""):
        pending_id = self.store.create_pending(
            conversation_id,
            original_text,
            "confirm",
            question,
            [],
            self.ttl_seconds,
            action_type=action_type,
            action_payload=action_payload,
        )
        return {
            "id": pending_id,
            "missing_slot": "confirm",
            "action_type": action_type,
            "question": question,
        }

    def handle(self, pending, text):
        normalized = normalize_text(text)

        # 同名任务改期（D94）：问的是「改原来那条，还是另记一条」，
        # 不是普通的是/否，所以单独走一条分支。
        if pending.get("action_type") == "task_reschedule":
            return self._handle_reschedule(pending, text)

        if any(word in normalized for word in NO_WORDS):
            self.store.record_proposal(
                pending.get("action_type") or "confirm",
                pending.get("payload") or {},
                "cancelled",
                "用户取消",
            )
            self.store.clear_pending(pending["id"])
            return {"kind": "cancelled", "reply": "好的，已取消。"}

        if any(word in normalized for word in YES_WORDS):
            try:
                result = self._execute(pending)
            except Exception as exc:
                result = {
                    "kind": "done",
                    "type": "chat",
                    "domain": "confirm",
                    "action": "error",
                    "reply": f"操作失败：{exc}",
                }
            self.store.clear_pending(pending["id"])
            return result

        return {"kind": "reask", "reply": pending["question"]}

    # 「另记一条」的说法；先于取消词判断——「不是」在这里是「不是同一件事」，
    # 而 NO_WORDS 里的「不」会把它当取消。
    _NEW_TASK_WORDS = (
        "另", "新的", "新记", "两条", "分开", "不是", "不一样", "单独", "再加",
    )
    # 「改那条」「挪过去」这类回答也算同意改期（YES_WORDS 里没有「改」）
    _MOVE_WORDS = ("改", "挪", "原来那条", "那条")

    def _handle_reschedule(self, pending, text):
        """同名任务改期：改原来那条 / 另记一条 / 算了，三选一（D94）。"""
        normalized = normalize_text(text)
        payload = pending.get("payload") or {}

        if any(word in normalized for word in self._NEW_TASK_WORDS):
            return self._create_alongside(pending, payload)
        if any(word in normalized for word in NO_WORDS):
            self.store.record_proposal(
                "task_reschedule", payload, "cancelled", "用户没让改"
            )
            self.store.clear_pending(pending["id"])
            return {"kind": "cancelled", "reply": "好，那就不动了。"}
        if any(word in normalized for word in self._MOVE_WORDS) \
                or any(word in normalized for word in YES_WORDS):
            return self._apply_reschedule(pending, payload)
        return {"kind": "reask", "reply": pending["question"]}

    def _apply_reschedule(self, pending, payload):
        """确认之后把原来那条改到新时间；时刻和提醒方式都按这次说的来。"""
        if self.tasks is None:
            self.store.clear_pending(pending["id"])
            return {
                "kind": "done", "type": "chat", "domain": "tasks",
                "action": "error", "reply": "任务模块没启用，没改。",
            }
        try:
            updated = self.tasks.postpone(
                payload.get("task_id"), due_at=payload.get("due_at")
            )
        except ValueError as exc:
            self.store.clear_pending(pending["id"])
            return {
                "kind": "done", "type": "chat", "domain": "tasks",
                "action": "error", "reply": "改期失败：%s" % exc,
            }
        if updated is None:
            self.store.clear_pending(pending["id"])
            return {
                "kind": "done", "type": "chat", "domain": "tasks",
                "action": "reschedule",
                "reply": "那条提醒已经办掉或取消了，我没动它。",
            }

        mode = payload.get("mode")
        if mode and mode != updated.get("mode"):
            try:
                self.tasks.update(updated["id"], mode=mode)
            except ValueError:
                pass

        reply = "已把「%s」挪到%s。" % (
            updated.get("title") or payload.get("title") or "这件事",
            wording.speak_datetime(updated.get("due_at")) or "新时间",
        )
        self.store.record_proposal("task_reschedule", payload, "committed", reply)
        self.store.clear_pending(pending["id"])
        return {
            "kind": "done", "type": "record", "domain": "tasks",
            "action": "reschedule", "reply": reply,
        }

    def _create_alongside(self, pending, payload):
        """用户说「另记一条」：原任务不动，新建一条。"""
        new_task = payload.get("new_task") or {}
        if self.tasks is None:
            self.store.clear_pending(pending["id"])
            return {
                "kind": "done", "type": "chat", "domain": "tasks",
                "action": "error", "reply": "任务模块没启用，没记。",
            }
        try:
            task = self.tasks.add(
                new_task.get("title"),
                new_task.get("due_at"),
                new_task.get("type") or "custom",
                recur=new_task.get("recur") or "",
                mode=new_task.get("mode") or "timely",
            )
        except ValueError as exc:
            self.store.clear_pending(pending["id"])
            return {
                "kind": "done", "type": "chat", "domain": "tasks",
                "action": "error", "reply": "没记成：%s" % exc,
            }

        reply = "另记了一条：「%s」，%s。" % (
            task["title"],
            wording.speak_datetime(task.get("due_at")) or "时间未定",
        )
        self.store.record_proposal("task_reschedule", payload, "committed", reply)
        self.store.clear_pending(pending["id"])
        return {
            "kind": "done", "type": "record", "domain": "tasks",
            "action": "create", "reply": reply,
        }

    def _execute(self, pending):
        action_type = pending.get("action_type")
        payload = pending.get("payload") or {}

        # 打印（D61）：确认后由适配器出纸，回执用参数和返回值拼，不让模型复述。
        if action_type == "print_file" and self.print_runner is not None:
            try:
                result = self.print_runner(payload)
            except Exception as exc:
                return {
                    "kind": "done",
                    "type": "chat",
                    "domain": "printer",
                    "action": "error",
                    "reply": f"打印失败：{exc}",
                }
            if not (isinstance(result, dict) and result.get("ok")):
                return {
                    "kind": "done",
                    "type": "chat",
                    "domain": "printer",
                    "action": "error",
                    "reply": str(result) or "打印失败，检查一下打印机。",
                }
            reply = wording.print_reply(payload, result)
            self.store.record_proposal(
                "print_file",
                {key: payload.get(key) for key in ("name", "copies", "pages", "printer")},
                "committed",
                reply,
            )
            return {
                "kind": "done",
                "type": "chat",
                "domain": "printer",
                "action": "print",
                "reply": reply,
            }

        # 画像（D59）：进来时已经被用户点头，这里只负责落库和回显。
        # 审计的 committed 由 ProposalService.store_profile 记，不在这里重复记。
        if action_type == "profile_set" and self.tool_runner is not None:
            try:
                result = str(self.tool_runner(action_type, payload))
            except Exception as exc:
                return {
                    "kind": "done",
                    "type": "chat",
                    "domain": "profile",
                    "action": "error",
                    "reply": f"操作失败：{exc}",
                }
            if result.startswith("已保存画像"):
                return {
                    "kind": "done",
                    "type": "record",
                    "domain": "profile",
                    "action": "create",
                    "reply": wording.profile_reply(payload),
                }
            return {
                "kind": "done",
                "type": "chat",
                "domain": "profile",
                "action": "error",
                "reply": result,
            }

        if action_type in WRITE_ACTIONS and self.tool_runner is not None:
            try:
                result = str(self.tool_runner(action_type, payload))
            except Exception as exc:  # 写库失败也要给出可读回复，不向 API 抛错
                return {
                    "kind": "done",
                    "type": "chat",
                    "domain": _WRITE_DOMAINS.get(action_type, "confirm"),
                    "action": "error",
                    "reply": f"操作失败：{exc}",
                }
            self.store.record_proposal(action_type, payload, "committed", result)
            return {
                "kind": "done",
                "type": "record",
                "domain": _WRITE_DOMAINS.get(action_type, "confirm"),
                "action": "create",
                "reply": _written_reply(action_type, payload, result),
            }

        if action_type == "memory_delete":
            keywords = str(payload.get("keywords") or "")
            deleted = self.memory.delete_by_keywords(keywords)
            self.store.record_proposal(
                "memory_delete",
                {"keywords": keywords, "deleted": len(deleted)},
                "committed",
                f"删除 {len(deleted)} 条",
            )
            if deleted:
                return {
                    "kind": "done",
                    "type": "delete",
                    "domain": "memory",
                    "action": "delete",
                    "reply": f"已删除 {len(deleted)} 条关于{keywords}的记忆。",
                    "deleted": deleted,
                }
            return {
                "kind": "done",
                "type": "chat",
                "domain": "memory",
                "action": "delete",
                "reply": "没有找到要删除的记忆。",
            }

        if action_type == "item_delete":
            name = str(payload.get("name") or "")
            resolved = self.items.resolve_name(name) or name
            deleted = self.items.delete_exact(resolved)
            self.store.record_proposal(
                "item_delete",
                {"name": name, "deleted": len(deleted)},
                "committed",
                f"删除 {len(deleted)} 个物品",
            )
            if deleted:
                names = "、".join(item["name"] for item in deleted)
                return {
                    "kind": "done",
                    "type": "chat",
                    "domain": "items",
                    "action": "delete",
                    "reply": f"已删除 {len(deleted)} 个物品：{names}。",
                }
            return {
                "kind": "done",
                "type": "chat",
                "domain": "items",
                "action": "delete",
                "reply": f"没有叫「{name}」的物品，什么都没删。",
            }

        return {
            "kind": "done",
            "type": "chat",
            "domain": "confirm",
            "action": "error",
            "reply": "该操作暂未接入，已取消。",
        }


def _written_reply(action_type, payload, result):
    """确认之后怎么回话。

    工具返回的是给日志和审计看的（里面是 ISO 日期），回话要用参数拼成人话，
    否则 TTS 会把「2026-12-02」念成「二零二六 杠 十二 杠 零二」。
    事实被覆盖时「原值已失效」只在返回里，模板要补上。
    """
    if wording.looks_written(action_type, result):
        reply = "已记好：%s。" % wording.summary(action_type, payload)
        note = wording.replaced_note(result)
        if note:
            reply += note
        return reply
    return str(result)