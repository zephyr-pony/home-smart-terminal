"""夜间画像提炼（D84）：从昨天的对话里找「稳定偏好」，只写候选、等用户点头。

为什么不放在对话里让模型顺手记：语音链路里它正忙着答问题、还要压延迟，
`profile_set` 几乎不会被主动调用——画像层就这么一直是空的。而且当场判断容易
把一次性的要求（「这次帮我记成明天」）当成偏好；回头看一眼整天的话，
「昨天也说过」这种判据才成立。

为什么产物只是「候选」：D59 定过，模型推断的偏好只提议、不直接写。这里沿用：
候选进 `proposals`（status=proposed），网页上点「采纳」才落 `用户/...`。

防编造：模型给的 evidence 必须是某条用户原话里的子串，对不上就整条丢掉——
和记忆摘要 `summary_grounded` 是同一个思路（宁可少记，不许编）。

跨天与动态（2026-12-01，用户定）：回看 `LOOKBACK_DAYS` 天，习惯只要在窗口里
出现过两次就算——今晚重复出现也能成为候选；反过来，`STALE_DAYS` 天没再被观察到
的「看出来的习惯」会自动失效（`Facts.expire_stale_profiles`），不再注入上下文。
说过的偏好（「我不吃辣」「叫我老王」）不随时间退场。已采纳的习惯如果这次提炼出
新的说法，会再走一次确认，采纳后旧值标 `valid_to`。

按人分（2026-11-30）：声纹认出来的人随对话记录落 `speaker`。提炼时**按人分组**，
每个人的候选挂 `用户/<名字>` 下；没认出是谁的话仍挂家庭级 `用户`。分组还顺带
挡住了「把 A 的话记成 B 的偏好」：证据只在那个人自己的原话里找。
"""
import json
import logging
import re
from datetime import datetime, timedelta

from domain.facts import profile_subject

logger = logging.getLogger(__name__)

MAX_CANDIDATES = 3
MAX_PREDICATE_CHARS = 12
MAX_VALUE_CHARS = 60
MAX_EVIDENCE_CHARS = 40
MIN_USER_TURNS = 3
MAX_TRANSCRIPT_CHARS = 6000
# 一晚最多给几个人各跑一次提炼：家里一般两三个人，多出来的按说话多少排
MAX_SPEAKER_RUNS = 4
# 回看几天。习惯是「最近还在这样」，所以按滑动窗口判：窗口内出现就算，
# 窗口外没人再提就该退场（2026-12-01 用户定：习惯要能动态更新）。
LOOKBACK_DAYS = 7
# 习惯多久没再出现就失效。和窗口一致：窗口里看不到，就说明最近不这样了。
STALE_DAYS = 7

_STRIP_RE = re.compile(r"[\s\W_]+", re.UNICODE)
# 「这是习惯」的说法：自称重复的候选必须跨天有证据，否则就是一次性行为
# （2026-12-01：真机验收那一晚连着问了四遍「今天有什么提醒」，夜里被提炼成
# 「频繁询问当天有什么提醒，习惯依赖提醒事项」——都在同一天同一件事上）。
_REPEAT_RE = re.compile(
    r"频繁|经常|总是|老是|多次|每天|每次|反复|习惯|常常|总爱|爱听|爱看|爱吃|连续"
)


def _flat(text):
    """去掉标点和空白，做「证据是不是原话」的比对。"""
    return _STRIP_RE.sub("", str(text or ""))


def _clip(text, limit):
    text = str(text or "").strip()
    return text[:limit]


def _evidences(raw):
    """证据可以是字符串（老格式）或字符串数组（跨天的习惯要给两条）。"""
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        items = []
    result = []
    for item in items:
        text = _clip(item, MAX_EVIDENCE_CHARS)
        if text:
            result.append(text)
    return result[:4]


class ProfileMiner:
    def __init__(self, dialogue, proposals, llm, subject="用户",
                 max_candidates=MAX_CANDIDATES):
        self.dialogue = dialogue
        self.proposals = proposals
        self.llm = llm
        self.subject = subject
        self.max_candidates = max_candidates

    def run(self, now=None, days=None):
        """读最近几天的对话，产出候选画像，顺手让不再出现的习惯退场。

        Args:
            now: 注入当前时间（测试用）
            days: 回看几天（默认 LOOKBACK_DAYS；测试用）

        Returns:
            dict: {"turns": 用户说了几句, "candidates": 记下几条候选,
                   "skipped": 重复/没证据丢掉几条, "people": 按人跑了几组,
                   "expired": 这次让几条老习惯退场}
        """
        now = now or datetime.now()
        window = max(1, int(days or LOOKBACK_DAYS))
        result = {"turns": 0, "candidates": 0, "skipped": 0, "people": 0,
                  "expired": self._decay(now)}
        since = (now - timedelta(days=window)).isoformat()
        turns = self.dialogue.since(since, limit=800)
        users = [t for t in turns if t.get("role") == "user"]
        result["turns"] = len(users)
        if len(users) < MIN_USER_TURNS:
            # 一天没几句话就别花模型调用；但上面的退场检查照跑
            return result

        groups = self._groups(users)
        for name, group in groups[:MAX_SPEAKER_RUNS]:
            if len(group) < MIN_USER_TURNS:
                continue
            subject = profile_subject(name) if name else self.subject
            texts = [_flat(turn.get("text")) for turn in group]
            try:
                candidates = self._extract(group, name)
            except Exception as exc:
                logger.warning("画像提炼失败（%s）：%s", name or "家庭", exc)
                continue
            result["people"] += 1
            for item in candidates:
                payload = self._clean(item, texts, subject)
                if payload is None:
                    result["skipped"] += 1
                    continue
                if self._already_known(payload):
                    result["skipped"] += 1
                    continue
                key = "%s|%s|%s" % (
                    payload["subject"], payload["predicate"], payload["value"],
                )
                if self._already_proposed(key):
                    result["skipped"] += 1
                    continue
                self.proposals.record_profile_proposal(payload, note="来自对话提炼")
                result["candidates"] += 1
                if result["candidates"] >= self.max_candidates:
                    return result
        return result

    def _decay(self, now):
        """让最近没再出现的「习惯」退场（说过的偏好不动）。"""
        facts = getattr(self.proposals, "facts", None)
        expire = getattr(facts, "expire_stale_profiles", None)
        if not callable(expire):
            return 0
        try:
            return int(expire(days=STALE_DAYS, now=now) or 0)
        except Exception as exc:
            logger.warning("画像失效检查失败：%s", exc)
            return 0

    @staticmethod
    def _groups(users):
        """按说话人分组：有名字的按说话多少排前面，没认出来的算家庭级一组。"""
        groups = {}
        for turn in users:
            name = str(turn.get("speaker") or "").strip()
            groups.setdefault(name, []).append(turn)
        named = sorted(
            ((name, group) for name, group in groups.items() if name),
            key=lambda item: (-len(item[1]), item[0]),
        )
        anonymous = groups.get("")
        return named + ([("", anonymous)] if anonymous else [])

    def _extract(self, turns, name=""):
        """一次模型调用：把这个人（或家庭级）的话变成候选 JSON。"""
        lines = []
        budget = MAX_TRANSCRIPT_CHARS
        for turn in turns:
            line = "用户：%s" % _clip(turn.get("text"), 120)
            if budget - len(line) <= 0:
                break
            budget -= len(line)
            lines.append(line)
        if name:
            intro = "下面是「%s」最近%d天说过的话（用户 = %s）。只提炼这个人的稳定偏好，" \
                    "不要把别人的话算进来。" % (name, LOOKBACK_DAYS, name)
        else:
            intro = "下面是这个家庭最近%d天里、还没认出是谁说的话（用户 = 家里人）。" % LOOKBACK_DAYS
        prompt = (
            "%s\n\n"
            "%s\n\n"
            "找出「关于用户本人」、以后聊天时用得上的稳定偏好。两类：\n"
            "1. kind=said：用户明确说过的偏好，例如「我不吃辣」「我怕冷」「叫我老王」。\n"
            "2. kind=seen：从行为里推断出的习惯，要在这几天的对话里出现两次以上；"
            "只出现一次的行为不要写成习惯。\n"
            "3. 以下都不算偏好，一律不要输出：事实信息（户号、地址、电话、生日、谁是谁）；"
            "一次性请求（「这次帮我记成明天」「把灯关了」）；"
            "**向助手提问或下命令**（问今天有什么提醒、问天气、让讲个笑话、"
            "让看看桌上有什么）——这些是「这次要做什么」，不是他的偏好。\n"
            "4. evidence 是数组，每条照抄用户原话，不超过%d字。\n"
            "5. 最多%d条；没有就输出 []。\n\n"
            "只输出 JSON 数组，不要解释。格式：\n"
            '[{"kind": "said", "predicate": "怕冷", "value": "冬天要把室温调到 24 度以上", '
            '"evidence": ["今天好冷啊，帮我调到 24 度"]}]\n'
            "predicate 是短属性名（不超过%d字），value 是一句结论（不超过%d字）。"
        ) % (
            intro, "\n".join(lines), MAX_EVIDENCE_CHARS, self.max_candidates,
            MAX_PREDICATE_CHARS, MAX_VALUE_CHARS,
        )
        data = self.llm.chat(
            [
                {"role": "system", "content": "你从家庭对话里提炼用户偏好，只输出 JSON。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.1,
            max_tokens=400,
        )
        content = data["choices"][0]["message"].get("content") or ""
        return _parse_json_list(content)

    def _clean(self, item, texts, subject):
        """校验一条候选：字段长度、证据要能在原话里找到，习惯要出现两次。

        习惯（kind=seen）按「窗口内出现过两次」判，不要求跨天：今晚重复出现
        也能成为候选，最近几天不再出现就由 `_decay` 让它退场（2026-12-01 用户定）。
        两次必须是**两句不同的话**——同一句在一条记录里出现两次只算一次。
        """
        if not isinstance(item, dict):
            return None
        predicate = _clip(item.get("predicate"), MAX_PREDICATE_CHARS)
        value = _clip(item.get("value"), MAX_VALUE_CHARS)
        evidences = _evidences(item.get("evidence"))
        if not predicate or not value or not evidences:
            return None
        # 编造的证据一律丢掉：模型很容易把「经常」写成一句用户没说过的话。
        # 空证据同样丢掉——「没说证据」不是「证据对得上」，否则防编造就形同虚设。
        hit_turns = set()
        for evidence in evidences:
            flat_evidence = _flat(evidence)
            hits = {
                index for index, text in enumerate(texts)
                if flat_evidence and flat_evidence in text
            }
            if not hits:
                return None
            hit_turns.update(hits)
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in ("said", "seen"):
            # 老格式没有 kind：看结论里有没有「频繁/经常」这类说法
            kind = "seen" if _REPEAT_RE.search(predicate + value) else "said"
        if kind == "seen" and len(hit_turns) < 2:
            return None
        return {
            "subject": subject,
            "predicate": predicate,
            "value": value,
            "evidence": "；".join(evidences)[:MAX_EVIDENCE_CHARS * 2],
            "kind": kind,
        }

    def _already_known(self, payload):
        """已经写成画像的就不再提；但「又被看到」要刷新时间，别让习惯过期。"""
        facts = getattr(self.proposals, "facts", None)
        if facts is None:
            return False
        try:
            rows = facts.search(
                subject=payload["subject"], predicate=payload["predicate"],
            )
        except Exception:
            return False
        if not any(row.get("value") == payload["value"] for row in rows):
            return False
        if payload.get("kind") == "seen":
            touch = getattr(facts, "touch_profile", None)
            if callable(touch):
                try:
                    touch(payload["subject"], payload["predicate"])
                except Exception as exc:
                    logger.warning("刷新画像时间失败：%s", exc)
        return True

    def _already_proposed(self, key):
        """等确认的、已采纳的都不再重复提；被忽略过的也认账，不纠缠。"""
        try:
            rows = self.proposals.store.list_proposals(
                200, action_type="profile_set",
            )
        except Exception:
            return False
        for row in rows:
            if row.get("status") not in ("proposed", "committed", "cancelled"):
                continue
            payload = row.get("payload") or {}
            other = "%s|%s|%s" % (
                payload.get("subject"), payload.get("predicate"),
                payload.get("value"),
            )
            if other == key:
                return True
        return False


def _parse_json_list(content):
    """容错解析：模型偶尔会带 ```json 围栏或前置说明。"""
    text = str(content or "").strip()
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return data[:MAX_CANDIDATES * 2]
