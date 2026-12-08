"""写操作提案与提交：统一入口、幂等、审计。

工具层不再直接调 memory.store / items.add，而是交给 ProposalService。
低风险创建动作在提案校验通过后立即提交；删除/付款等高风险动作后续再加确认。
"""
import hashlib
import json
import re
from datetime import datetime, timedelta

from agent import wording
from agent.dates import parse_date_text
from config import PROPOSAL_DEDUPE_SECONDS
from domain.store import normalize_text

# 这些话是在说「已经办完了/别提醒了」，不是要改时间
_DONE_WORDS = ("交了", "付了", "缴了", "办好了", "搞定了", "不用了", "取消", "删掉")
# 句子里有「改到/挪到」这类词，是明确在改期，不用再问「改还是另记」
_RESCHEDULE_WORDS = (
    "改到", "改成", "改在", "挪到", "移到", "推到", "延到", "顺延", "往后推",
)
# 标题里的括号/分隔：拆成段来比对，避免「交电费（自己家）」认不出「交电费」
_TITLE_SPLIT_RE = re.compile(r"[（）()【】\[\]、，,；;/\s]+")


def _title_segments(title):
    parts = [normalize_text(part) for part in _TITLE_SPLIT_RE.split(str(title or ""))]
    return [part for part in parts if len(part) >= 2]


def _title_bare(title):
    """去掉括号里的限定，只留主干：「交电费（自己家）」→ 交电费。"""
    head = re.split(r"[（(【\[]", str(title or ""), 1)[0]
    return normalize_text(head)


def _effective_due(due_at, old_due):
    """按 `Tasks.postpone` 的口径算改期后的时间：只给日期时保留原时刻。

    返回 (新时间, 原时间)；任一解析不出来时新时间为 None（调用方当作「没有冲突」）。
    """
    try:
        new = datetime.fromisoformat(str(due_at))
        old = datetime.fromisoformat(str(old_due)) if old_due else None
    except (TypeError, ValueError):
        return None, None
    if "T" not in str(due_at) and old is not None:
        new = new.replace(
            hour=old.hour, minute=old.minute, second=old.second,
            microsecond=old.microsecond,
        )
    return new, old


class ProposalService:
    def __init__(self, store, memory, items, tasks=None, facts=None):
        self.store = store
        self.memory = memory
        self.items = items
        self.tasks = tasks
        self.facts = facts

    def store_memory(self, text, summary=None):
        text = str(text or "").strip()
        summary = str(summary or "").strip() or None
        if not text:
            return "无法记录：记忆原文不能为空"

        payload = {"text": text, "summary": summary}
        return self._commit(
            "memory_store",
            payload,
            lambda: self.memory.store(text, summary),
            "已存储",
        )

    def add_item(self, name, expiry_date=None):
        name = str(name or "").strip()
        if not name:
            return "无法添加物品：物品名称不能为空"

        # 同名物品合并：不然一周里说两次「牛奶下周三过期」就会变成两条、提醒两次
        existing = None
        find_active = getattr(self.items, "find_active_by_name", None)
        if find_active is not None:
            existing = find_active(name)
        if existing is not None:
            return self._merge_item(existing, expiry_date)

        payload = {"name": name, "expiry_date": expiry_date or None}
        key = self._key("item_add", payload)
        duplicate = self._recent_duplicate(key)
        if duplicate and duplicate["status"] in ("committed", "duplicate"):
            self._record("item_add", payload, "duplicate", "重复提案，未写入", key)
            return "已存在相同物品，未重复添加"

        try:
            item = self.items.add(name, expiry_date)
        except ValueError as exc:
            self._record("item_add", payload, "rejected", str(exc), key)
            return f"无法添加物品：{exc}"

        payload["expiry_date"] = item["expiry_date"]
        message = (
            f"已添加物品：{item['name']}，"
            f"到期日 {item['expiry_date'] or '未知'}"
        )
        self._record("item_add", payload, "committed", message, key)
        return message

    def _merge_item(self, existing, expiry_date):
        """同名物品已存在：只在有新日期时更新，避免清单里出现重复条目。"""
        name = existing.get("name", "")
        old_expiry = existing.get("expiry_date")
        if expiry_date in (None, ""):
            return "已存在物品：%s，到期日 %s，未重复添加" % (name, old_expiry or "未知")

        try:
            item = self.items.update_expiry(existing["id"], expiry_date)
        except ValueError as exc:
            self._record(
                "item_add",
                {"name": name, "expiry_date": expiry_date},
                "rejected",
                str(exc),
            )
            return f"无法更新物品：{exc}"
        if item is None:
            return f"没有找到物品：{name}"

        if old_expiry == item["expiry_date"]:
            return "已存在物品：%s，到期日 %s，未重复添加" % (name, item["expiry_date"])
        message = "已更新物品：%s，到期日 %s → %s" % (
            name, old_expiry or "未知", item["expiry_date"] or "未知",
        )
        self._record(
            "item_add",
            {"name": name, "expiry_date": item["expiry_date"]},
            "merged",
            message,
        )
        return message

    def add_item_batch(self, rows, source="receipt", receipt=None):
        """小票解析出来的一批东西（D103）：用户在网页上改完、点过「记上」才走到这里。

        - 清单里还有同名的（买了新的一批）→ 更新日期和那几列，不留两行；
        - 没有就新增；
        - 一批只记一条审计：11 行记 11 条提案，用户看到的其实是一次确认；
        - 带价格的行走 `record_purchases` 追加价格流水（D108），同名不覆盖历史。

        不做 `_key` 去重：同一张小票连点两次会走「更新」分支，结果一样，
        但审计里该有两次「记上」的记录，那是用户真的点了两次。
        """
        rows = list(rows or [])
        if not rows:
            return {"added": [], "updated": [], "failed": [],
                    "message": "没有要记的东西"}
        supports_info = hasattr(self.items, "update_item")
        added, updated, failed = [], [], []
        for row in rows:
            name = str(row.get("name") or "").strip()
            if not name:
                continue
            expiry_date = row.get("expiry_date") or None
            extra = {
                "spec": row.get("spec"), "category": row.get("category"),
                "storage": row.get("storage"), "keep_from": row.get("keep_from"),
                "action": row.get("action"), "source": row.get("source") or source,
                "kind": row.get("kind"),
            }
            try:
                existing = None
                if supports_info:
                    existing = self.items.find_active_by_name(name)
                if existing is not None:
                    item = self.items.update_item(existing["id"], expiry_date, **extra)
                    if item is not None:
                        updated.append(item)
                    else:
                        failed.append(name)
                elif supports_info:
                    added.append(self.items.add(name, expiry_date, **extra))
                else:
                    added.append(self.items.add(name, expiry_date))
            except ValueError as exc:
                failed.append("%s（%s）" % (name, exc))

        purchases = 0
        if receipt and hasattr(self.items, "record_purchases"):
            ok_names = {item.get("name") for item in (added + updated)}
            price_rows = [row for row in rows
                          if str(row.get("name") or "").strip() in ok_names]
            if price_rows:
                purchases = self.items.record_purchases(
                    price_rows,
                    receipt_id=receipt.get("receipt_id", ""),
                    bought_at=receipt.get("bought_at", ""),
                    store=receipt.get("store", ""),
                    source=source,
                )

        count = len(added) + len(updated)
        if count:
            message = "记了 %d 项物品" % count
            if updated:
                message += "（其中 %d 项是更新原来的）" % len(updated)
        else:
            message = "一项都没记上"
        if failed:
            message += "，%d 项没记成：%s" % (len(failed), "、".join(failed))
        if purchases:
            message += "，%d 条价格流水" % purchases
        payload = {
            "count": count,
            "purchases": purchases,
            "names": [row.get("name") for row in added + updated],
            "failed": failed,
            "source": source,
        }
        self._record("food_add", payload, "committed" if count else "rejected", message)
        return {"added": added, "updated": updated, "failed": failed,
                "purchases": purchases, "message": message}

    def add_task(self, title, due_at=None, type="custom", recur="", mode="timely"):
        if self.tasks is None:
            return "任务模块未启用"
        title = str(title or "").strip()
        if not title:
            return "无法创建任务：任务标题不能为空"

        payload = {
            "title": title, "due_at": due_at or None, "type": type,
            "recur": str(recur or "").strip(),
            "mode": str(mode or "").strip() or "timely",
        }
        key = self._key("task_add", payload)
        duplicate = self._recent_duplicate(key)
        if duplicate and duplicate["status"] in ("committed", "duplicate"):
            self._record("task_add", payload, "duplicate", "重复提案，未写入", key)
            return "已存在相同任务，未重复创建"

        # 同一件事又说一次：库里有同名、还没办完的一次性任务时，改那条而不是再记一条。
        # 不然「交电费」这类隔几天就说一次的事，看板上会堆成两行、提醒两遍（物品那边
        # 也是同名合并，这里对齐）。周期任务、已办完的都不合并——那是下一次。
        existing = self._open_same_task(title, payload["recur"])
        if existing is not None:
            merged = self._reschedule_task(existing, due_at, payload)
            if merged:
                return merged

        try:
            task = self.tasks.add(
                title, due_at, type, recur=payload["recur"], mode=payload["mode"],
            )
        except ValueError as exc:
            self._record("task_add", payload, "rejected", str(exc), key)
            return f"无法创建任务：{exc}"

        message = (
            f"已创建任务 #{task['id']}：{task['title']}，"
            f"时间 {task['due_at'] or '未定'}"
        )
        # 周期任务必须带上标签：只说「时间 2026-12-09T08:00:00」会让模型念成
        # 「吃药，时间 2026-12-09T08:00:00」，用户听不出这是「每天早上八点」。
        # `tools/tasks.py` 的 `add_task` 一直带这个标签，这里漏了（2026-12-08 发现）。
        label = wording.recur_label(task.get("recur"), task.get("due_at"))
        if label:
            message += "，%s" % label
        self._record("task_add", payload, "committed", message, key)
        return message

    @staticmethod
    def _task_name_key(title):
        """比名字时忽略空格和大小写：语音识别出来的「交 电费」也是同一件事。"""
        return "".join(str(title or "").split()).casefold()

    def task_reschedule_conflict(self, title, due_at, recur="", type="custom",
                                 mode="timely"):
        """同名任务还没办完、这次又要换个时间：返回要确认的内容，不动库（D94）。

        agent loop 先拿它问一句「改原来那条，还是另记一条」，回答后才动；
        没有确认流程的调用方走 `add_task` 里的合并兜底。
        """
        if self.tasks is None or not due_at:
            return None
        recur = str(recur or "").strip()
        existing = self._open_same_task(title, recur)
        if existing is None:
            return None
        new_due, old_due = _effective_due(due_at, existing.get("due_at"))
        if new_due is None or new_due == old_due:
            return None
        return {
            "task_id": existing["id"],
            "title": existing.get("title") or str(title or "").strip(),
            "old_due": existing.get("due_at"),
            "due_at": new_due.isoformat(),
            "mode": str(mode or "").strip() or "timely",
            "new_task": {
                "title": str(title or "").strip(),
                "due_at": new_due.isoformat(),
                "type": str(type or "custom").strip(),
                "recur": recur,
                "mode": str(mode or "").strip() or "timely",
            },
        }

    def reschedule_conflict_for_text(self, text, today=None):
        """用户这句话本身就在给某条没办完的任务换时间：返回要确认的内容。

        为什么在调模型之前判断：模型有时不调 `task_add`、自己先反问一句
        「改原来那条还是另记一条」，等用户答「改那条」时它既拿不到 id 也
        凑不出日期（真机上 `task_update` 空参数、`task_add` 被标题护栏拦下，
        2026-11-29）。这里的判据是确定性的：句子里出现了某个没办完任务的名字，
        又出现了一个能解析的日期，且和原到期时间不同。
        """
        if self.tasks is None or not text:
            return None
        normalized = normalize_text(text)
        if not normalized:
            return None
        if any(word in normalized for word in _DONE_WORDS):
            return None
        if any(word in normalized for word in _RESCHEDULE_WORDS):
            # 「取快递改到后天」是明确在改期（用户已经指了是哪件），
            # 只有「后天提醒我取快递」这种才需要问「改还是另记」
            return None
        parsed = parse_date_text(text, today)
        if not parsed or not parsed.get("date"):
            return None
        task = self._open_task_in_text(normalized)
        if task is None:
            return None
        due_at = parsed["date"]
        if parsed.get("time"):
            due_at = "%sT%s" % (due_at, parsed["time"])
        return self.task_reschedule_conflict(
            task.get("title"), due_at, "", task.get("type"), task.get("mode"),
        )

    def _open_task_in_text(self, normalized_text):
        """句子里提到了哪条没办完的一次性任务。

        标题按括号/标点拆段（「交电费（自己家）」→ 交电费 / 自己家）：
        - 每一段都在句子里 → 强命中（说了「自己家」就知道是那一笔）
        - 只有主干在句子里 → 弱命中（只说「交电费」）
        强命中优先；同一档并列就算没认出来，交给模型——两笔同名不同家时，
        替用户挑一条比多问一句糟。
        """
        try:
            rows = self.tasks.list_all()
        except Exception:
            return None
        matches = []
        for task in rows:
            if task.get("status") not in ("pending", "reminded"):
                continue
            if task.get("recur") or task.get("entity_id"):
                continue
            segments = _title_segments(task.get("title"))
            if segments and all(s in normalized_text for s in segments):
                matches.append((2, sum(len(s) for s in segments), task))
                continue
            bare = _title_bare(task.get("title"))
            if len(bare) >= 2 and bare in normalized_text:
                matches.append((1, len(bare), task))
        if not matches:
            return None
        best_score = max((kind, length) for kind, length, _task in matches)
        best = [task for kind, length, task in matches if (kind, length) == best_score]
        return best[0] if len(best) == 1 else None

    def _open_same_task(self, title, recur):
        """同名的、还没办完的一次性任务；没有就返回 None。"""
        if recur or self.tasks is None:
            return None
        want = self._task_name_key(title)
        if not want:
            return None
        try:
            rows = self.tasks.list_all()
        except Exception:
            return None
        for task in rows:
            if task.get("status") not in ("pending", "reminded"):
                continue
            if task.get("recur"):
                continue
            # 只合并没挂实体的（`task_add` 也不带实体）；挂着爸妈家之类的不动
            if task.get("entity_id"):
                continue
            if self._task_name_key(task.get("title")) == want:
                return task
        return None

    def _reschedule_task(self, existing, due_at, payload):
        """把那条还没办完的同名任务改到新时间；改不了返回空串，让调用方退回新建。"""
        name = existing.get("title", "")
        old_due = existing.get("due_at")
        old_text = wording.speak_datetime(old_due) or "时间未定"

        if not due_at:
            message = "已有一条没办完的「%s」（%s），这次没说新时间，没有重复记" % (
                name, old_text,
            )
            self._record("task_add", payload, "duplicate", message)
            return message

        try:
            updated = self.tasks.postpone(existing["id"], due_at=due_at)
        except ValueError as exc:
            self._record("task_add", payload, "rejected", str(exc))
            return "无法改期：%s" % exc
        if updated is None:
            return ""  # 那一瞬间被办掉/取消了，退回普通新建

        new_text = wording.speak_datetime(updated.get("due_at")) or "时间未定"
        if updated.get("due_at") == old_due:
            message = "已经有一条「%s」就在 %s，没有重复记" % (name, old_text)
            self._record("task_add", payload, "duplicate", message)
            return message

        # 提醒方式跟着这次说的走（原来软、这次说准点，就该准点）
        mode = payload.get("mode")
        if mode and mode != updated.get("mode"):
            try:
                self.tasks.update(existing["id"], mode=mode)
            except ValueError:
                pass  # 模型给了个不认识的 mode，保持原样，别整次调用失败

        message = "已把原来那条「%s」（%s）改到 %s，没有新建重复任务" % (
            name, old_text, new_text,
        )
        self._record("task_add", payload, "merged", message)
        return message

    def store_fact(self, subject, predicate, value, source=None):
        if self.facts is None:
            return "事实模块未启用"
        payload = {
            "subject": str(subject or "").strip(),
            "predicate": str(predicate or "").strip(),
            "value": str(value or "").strip(),
            "source": source,
        }

        key = self._key("fact_store", payload)
        duplicate = self._recent_duplicate(key)
        if duplicate and duplicate["status"] in ("committed", "duplicate"):
            self._record("fact_store", payload, "duplicate", "重复提案，未写入", key)
            return "已存在相同事实，未重复保存"

        try:
            fact = self.facts.store(
                payload["subject"],
                payload["predicate"],
                payload["value"],
                source,
            )
        except ValueError as exc:
            self._record("fact_store", payload, "rejected", str(exc), key)
            return f"无法保存事实：{exc}"

        message = (
            f"已保存：{fact['subject']} · {fact['predicate']} = {fact['value']}"
        )
        replaced = fact.get("replaced") or []
        if replaced:
            message += "（原值 %s 已失效）" % "、".join(replaced)
        self._record("fact_store", payload, "committed", message, key)
        return message

    def record_profile_proposal(self, payload, note=""):
        """记一条「模型提议、等用户点头」的画像审计（D59）。

        和 store_profile 的 committed 分开记：网页端既能看模型猜了什么，
        也能看用户当时答没答应，猜错频繁的模型一眼就能发现。
        """
        self._record("profile_set", payload, "proposed", note)

    def store_profile(self, subject, predicate, value, evidence="", kind="said"):
        """画像写入：只应由「用户确认过的推断」调用。

        action_type 用 profile_set 而不是 fact_store，审计里才分得清
        「用户说的」和「模型猜的」——后者正是 D59 要盯住的东西。

        `kind` 区分说过的偏好（said）和看出来的习惯（seen）：习惯会随时间
        消退（`Facts.expire_stale_profiles`），说过的偏好不会。
        """
        if self.facts is None:
            return "画像模块未启用"
        payload = {
            "subject": str(subject or "").strip(),
            "predicate": str(predicate or "").strip(),
            "value": str(value or "").strip(),
            "evidence": str(evidence or "").strip(),
        }
        source = "模型推断"
        if payload["evidence"]:
            source += "：%s" % payload["evidence"][:80]

        key = self._key("profile_set", payload)
        duplicate = self._recent_duplicate(key)
        if duplicate and duplicate["status"] in ("committed", "duplicate"):
            self._record("profile_set", payload, "duplicate", "重复提案，未写入", key)
            return "已存在相同画像，未重复保存"

        try:
            fact = self.facts.store(
                payload["subject"],
                payload["predicate"],
                payload["value"],
                source,
                profile_kind="seen" if str(kind).strip().lower() == "seen" else "said",
            )
        except ValueError as exc:
            self._record("profile_set", payload, "rejected", str(exc), key)
            return f"无法保存画像：{exc}"

        message = (
            f"已保存画像：{fact['subject']} · {fact['predicate']} = {fact['value']}"
        )
        replaced = fact.get("replaced") or []
        if replaced:
            message += "（原值 %s 已失效）" % "、".join(replaced)
        self._record("profile_set", payload, "committed", message, key)
        return message

    def _commit(self, action_type, payload, write_fn, success_message):
        key = self._key(action_type, payload)
        duplicate = self._recent_duplicate(key)
        if duplicate and duplicate["status"] in ("committed", "duplicate"):
            self._record(action_type, payload, "duplicate", "重复提案，未写入", key)
            return "已存在相同记忆，未重复写入"

        try:
            write_fn()
        except Exception as exc:
            self._record(action_type, payload, "rejected", str(exc), key)
            return f"写入失败：{exc}"

        self._record(action_type, payload, "committed", success_message, key)
        return success_message

    def _recent_duplicate(self, key):
        since = (
            datetime.now() - timedelta(seconds=PROPOSAL_DEDUPE_SECONDS)
        ).isoformat()
        return self.store.find_recent_proposal(key, since)

    def _record(self, action_type, payload, status, result, key=None):
        self.store.record_proposal(
            action_type, payload, status, result, idempotency_key=key
        )

    @staticmethod
    def _key(action_type, payload):
        raw = action_type + ":" + json.dumps(
            payload, ensure_ascii=False, sort_keys=True
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
