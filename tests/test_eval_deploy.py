"""部署后评测的收尾（`scripts/eval_deploy.py`）：打报告 + 决定留不留。"""
import importlib.util
import json
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load():
    spec = importlib.util.spec_from_file_location(
        "xiaoma_eval_deploy", SCRIPTS / "eval_deploy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


eval_deploy = _load()


def _write(folder, filename, cases):
    """按 eval_accuracy.py --json 的形状写一份结果。"""
    path = Path(folder) / filename
    payload = {
        "version": 1, "started_at": "2026-11-29T12:00:00", "model": "m1",
        "cases": [
            {"name": name, "ok": ok, "known": False, "problems": [], "seconds": 1.0}
            for name, ok in cases
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return str(path)


def _last_line(capsys):
    return capsys.readouterr().out.strip().splitlines()[-1]


def test_drops_a_result_that_matches_the_baseline(tmp_path, capsys):
    prev = _write(tmp_path, "prev.json", [("提醒：a", False), ("记忆：b", True)])
    cur = _write(tmp_path, "cur.json", [("提醒：a", False), ("记忆：b", True)])

    assert eval_deploy.main([prev, cur]) == 0
    assert _last_line(capsys) == "DROP"


def test_keeps_a_result_with_a_regression(tmp_path, capsys):
    prev = _write(tmp_path, "prev.json", [("提醒：a", True)])
    cur = _write(tmp_path, "cur.json", [("提醒：a", False)])

    assert eval_deploy.main([prev, cur]) == 0
    out = capsys.readouterr().out
    assert "回归 1 条（部署不回滚，自己看要不要跟进）" in out
    assert out.strip().splitlines()[-1] == "KEEP"


def test_keeps_a_result_that_fixed_something(tmp_path, capsys):
    prev = _write(tmp_path, "prev.json", [("提醒：a", False)])
    cur = _write(tmp_path, "cur.json", [("提醒：a", True)])

    assert eval_deploy.main([prev, cur]) == 0
    assert _last_line(capsys) == "KEEP"


def test_unreadable_files_are_not_a_crash(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")

    assert eval_deploy.main([str(bad), str(bad)]) == 2
    assert "cases" in capsys.readouterr().err


def test_usage_error_when_arguments_are_missing(capsys):
    assert eval_deploy.main([]) == 2
    assert "用法" in capsys.readouterr().err
