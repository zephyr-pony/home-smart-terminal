"""部署脚本的收尾：和上一份评测比一比，并说明这份结果要不要留。

    python scripts/eval_deploy.py data/eval/deploy-abc-20261129-1215.json

打印对比报告（格式同 `eval_diff.py`），最后一行是 `KEEP` 或 `DROP`：
用例集合和失败集合都相同就 `DROP`——每次部署都跑一遍评测，全是老样子的话
攒一周就是几十个一样的文件，看的人反而找不到「哪次和哪次真的不同」。

**回归不在这里拦人**：脚本跑完时服务已经部署好了，为一次模型抖动把整套回滚
代价更大，所以这里只如实报告，要不要跟进由看日志的人定。这是 `eval_diff.py`
的补充而不是替代：那个负责「改完有没有改坏」的判据，在 CI/pytest 里用。

退出码：0 算完了（留不留看最后一行）；2 读不了文件。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import eval_compare  # noqa: E402  同目录，纯计算


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2:
        print("用法：eval_deploy.py 上一份.json 这次.json", file=sys.stderr)
        return 2
    prev_path, cur_path = argv
    try:
        prev = eval_compare.load(prev_path)
        cur = eval_compare.load(cur_path)
    except (OSError, ValueError) as exc:
        print("读不了结果：%s" % exc, file=sys.stderr)
        return 2

    comparison = eval_compare.compare(prev, cur)
    for line in eval_compare.format_report(prev, cur, comparison):
        print(line)
    blocking = eval_compare.blocking_regressions(comparison)
    if blocking:
        print("⚠️ 回归 %d 条（部署不回滚，自己看要不要跟进）" % len(blocking))
    print("DROP" if eval_compare.same_results(prev, cur) else "KEEP")
    return 0


if __name__ == "__main__":
    sys.exit(main())
