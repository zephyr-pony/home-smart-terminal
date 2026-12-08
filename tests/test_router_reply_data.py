"""D157「写回执 → 说人话」训练数据的守卫。

测试**自己跑两个脚本**生成到 tmp 目录，不依赖 `data/`——那里是 gitignore 的
（训练产物在 3070 上，和现有做法一致），CI 上本来就没有。

这几个断言都是**实测踩过的坑**，不是形式主义：

- 第一版把「所有回执 × 所有回复」做了笛卡尔积，结果「水费户号是12345678」
  配上了电费户号的回执——等于教模型说错话。
- 回复里出现 ISO 日期（`2026-12-16`）会被念成「二零二六减十二减十六」。
- 回复里出现原话和回执都没有的数字，等于在教模型编号码（D156 实测它会）。
"""
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")


def _run(script, *args):
    env = dict(os.environ, PYTHONPATH=ROOT)
    return subprocess.run(
        [sys.executable, os.path.join(SCRIPTS, script)] + list(args),
        check=True, capture_output=True, text=True, env=env,
    )


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """采真实回执 → 生成训练数据，都在临时目录里跑一遍。"""
    tmp = tmp_path_factory.mktemp("router")
    out = tmp / "router_reply.jsonl"
    _run("collect_router_receipts.py")
    _run("gen_router_reply_data.py", "-o", str(out))
    receipts_path = os.path.join(ROOT, "data", "tool_receipts.json")
    with open(receipts_path, encoding="utf-8") as fh:
        receipts = json.load(fh)
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    return rows, receipts


def test_generator_produces_data(built):
    rows, _ = built
    assert len(rows) >= 60, "样本太少，学不出东西"


def test_receipts_are_really_collected(built):
    """回执要么来自真实采集，要么是按真实格式拼的任务/物品。"""
    rows, receipts = built
    collected = set()
    for values in receipts.values():
        collected |= set(values)
    synthesized = {"task_add", "item_add", "item_add_updated",
                   "task_add_reschedule"}
    for row in rows:
        if row["receipt"] and row["receipt"] not in collected:
            assert row["group"] in synthesized, (
                "回执不是采来的：%s" % row["receipt"])


def test_reply_has_no_iso_date(built):
    """回复里不许出现 ISO 日期，否则语音会念成「二零二六减十二减十六」。"""
    rows, _ = built
    for row in rows:
        assert not re.search(r"\d{4}-\d{2}-\d{2}", row["text"]), (
            "ISO 日期进了回复：%s -> %s" % (row["user"], row["text"]))


def test_numbers_in_reply_are_grounded(built):
    """回复里的长数字必须在用户原话或回执里出现过。"""
    rows, _ = built
    for row in rows:
        for num in re.findall(r"\d{3,}", row["text"]):
            assert num in row["user"] or num in row["receipt"], (
                "回复里的数字没出处：%s -> %s" % (row["user"], row["text"]))


def test_every_group_has_samples(built):
    """每一类都要有样本：漏一类就等于那一类没训。"""
    rows, _ = built
    counts = {}
    for row in rows:
        counts[row["group"]] = counts.get(row["group"], 0) + 1
    for group in ("memory_store", "task_add", "item_add", "item_add_updated",
                  "fact_store", "fact_store_replace", "task_add_reschedule",
                  "chat"):
        assert counts.get(group, 0) > 0, "group 缺样本：%s" % group


def test_no_tool_calls_in_training_text(built):
    """这批数据只教「说人话」，不该包含 tool_call 文本（会教它重复调工具）。"""
    rows, _ = built
    for row in rows:
        assert "<function" not in row["text"], "回复里带了 tool_call 文本"
        assert "tool_calls" not in row["text"]


def test_generator_is_deterministic(tmp_path):
    """同一个种子必须生成同一份数据，否则「改了什么」说不清。"""
    _run("collect_router_receipts.py")
    out_a = tmp_path / "a.jsonl"
    out_b = tmp_path / "b.jsonl"
    _run("gen_router_reply_data.py", "-o", str(out_a))
    _run("gen_router_reply_data.py", "-o", str(out_b))
    assert out_a.read_text(encoding="utf-8") == out_b.read_text(encoding="utf-8")
