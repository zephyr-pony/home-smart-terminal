"""给 train_lora.py 加「工具已执行 -> 说一句人话」的样本分支（D157）。

## 改什么

`build_example` 原来只有两条路：
  - `row["tool"]` 非空 -> assistant 回 tool_call
  - 否则              -> assistant 回写死的 `NO_TOOL_REPLY`（「好呀，你说。」）

第三条路（这次加的）：`row["receipt"]` 非空 -> 前面插一段
`assistant 调工具 + user <tool_response>回执</tool_response>`，assistant 回
`row["text"]`。这正是 D156 查出来缺的那一类样本。

## 为什么不能只改 NO_TOOL_REPLY

那句话本身没错（闲聊时确实该说点什么），错在**所有**「不调工具」的样本都用它，
模型学成了「不管问什么都回这一句」。闲聊的答案改由数据里的 `text` 给。

## 怎么用

    python patch_train_lora.py            # 备份并改 C:\ai\work14\train_lora.py
"""
import os
import re
import shutil
import time

TARGET = r"C:\ai\work14\train_lora.py"
BACKUP_SUFFIX = ".bak-d157"

NEW_BUILD = '''def build_example(tok, tools, row):
    sys_text = SYS
    ctx = (row.get("context") or "").strip()
    if ctx:
        sys_text = sys_text + "\\n\\n" + ctx

    receipt = (row.get("receipt") or "").strip()
    msgs = [{"role": "system", "content": sys_text},
            {"role": "user", "content": row["user"]}]

    if receipt:
        # D157：工具已经执行过，让模型学「看到回执该说什么」。
        # 结构必须和线上一致：assistant 先给 tool_call，user 再带 <tool_response>。
        call = {"role": "assistant", "content": "", "tool_calls": [{
            "type": "function",
            "function": {"name": row.get("tool") or "fact_store",
                         "arguments": row.get("arguments") or {}}}]}
        msgs.append(call)
        msgs.append({"role": "tool", "tool_call_id": "call_0",
                     "content": receipt})
        asst = {"role": "assistant", "content": row["text"]}
    elif row.get("tool"):
        asst = {"role": "assistant", "content": "", "tool_calls": [{
            "type": "function",
            "function": {"name": row["tool"],
                         "arguments": row.get("arguments") or {}}}]}
    else:
        # 闲聊：答案由数据给（旧版一律写 NO_TOOL_REPLY，模型学成了只会这一句）
        asst = {"role": "assistant", "content": row.get("text") or NO_TOOL_REPLY}

    prompt = tok.apply_chat_template(msgs, tools=tools, add_generation_prompt=True,
                                     tokenize=False, enable_thinking=False)
    full = tok.apply_chat_template(msgs + [asst], tools=tools,
                                   add_generation_prompt=False,
                                   tokenize=False, enable_thinking=False)
    if not full.startswith(prompt):
        return None
    target = full[len(prompt):]
    if not target.strip():
        return None
    return (tok(prompt, add_special_tokens=False)["input_ids"],
            tok(target, add_special_tokens=False)["input_ids"])
'''


def main():
    src = open(TARGET, encoding="utf-8").read()

    if "D157" in src:
        print("已经打过补丁（找到 D157 标记），不动")
        return

    # 备份
    backup = TARGET + BACKUP_SUFFIX
    if not os.path.exists(backup):
        shutil.copy2(TARGET, backup)
        print("备份 -> %s" % backup)

    # 用正则抠出整个 build_example 函数（到下一个顶层 def 为止）
    pattern = re.compile(
        r"def build_example\(tok, tools, row\):.*?(?=\ndef |\nif __name__)",
        re.S)
    if not pattern.search(src):
        raise SystemExit("没找到 build_example，格式和预期不一样，先看一眼再改")

    new_src = pattern.sub(lambda _m: NEW_BUILD, src, count=1)
    assert "D157" in new_src

    open(TARGET, "w", encoding="utf-8", newline="\n").write(new_src)
    print("已打补丁 -> %s（%s）" % (TARGET, time.strftime("%H:%M:%S")))


if __name__ == "__main__":
    main()
