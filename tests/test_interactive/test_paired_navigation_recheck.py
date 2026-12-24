from pathlib import Path
from shutil import copyfile

import pytest

from benchmarks import paired_navigation_recheck as nav


def test_resume(tmp_path, monkeypatch):
    # Isolate the real advisory lock from an active benchmark process.
    for name in ("paired_navigation_recheck.py", "interactive_scene_pipeline.py",
                 "interactive_early_input.py"):
        copyfile(Path(nav.__file__).with_name(name), tmp_path / name)
    monkeypatch.setattr(nav, "__file__", str(tmp_path / "paired_navigation_recheck.py"))
    state = {"load": [1], "limits": {"CPU_Speed_Limit": 100, "CPU_Scheduler_Limit": 100}}
    monkeypatch.setattr(nav, "host", lambda: state)
    monkeypatch.setattr(nav, "wait_host", lambda: dict(state, previous=state))
    calls = []
    sleeps = []
    monkeypatch.setattr(nav.time, "sleep", sleeps.append)

    def first(version):
        if calls:
            raise InterruptedError
        with pytest.raises(BlockingIOError):
            nav.run_pairs(tmp_path, {}, first, resume=True)
        calls.append(version)
        return {}

    with pytest.raises(InterruptedError):
        nav.run_pairs(tmp_path, {}, first, cooldown=90)
    with pytest.raises(ValueError, match="drift"):
        nav.run_pairs(tmp_path, {}, first, resume=True)
    with pytest.raises(ValueError, match="drift"):
        nav.run_pairs(tmp_path, {"engine": "different"}, first, resume=True)
    rows = nav.run_pairs(tmp_path, {}, lambda v: calls.append(v) or {}, resume=True, cooldown=90)
    assert sleeps == [90] * 11  # ten saved samples plus one interrupted attempt
    assert calls == list(nav.VERSIONS + nav.VERSIONS[::-1]) * 2 + list(nav.VERSIONS)
    assert len(rows["v021"]) == len(rows["v023"]) == 5
    with pytest.raises(FileExistsError):
        nav.run_pairs(tmp_path, {}, first)


def test_navigation_boundaries():
    state = {"limits": {"CPU_Speed_Limit": 100, "CPU_Scheduler_Limit": 100}}
    rows = {v: [dict(pair=i, before=state, after=state,
                     sample=dict(post_pan_pick_ms=ms, post_pan_pick_identity=True))
                for i in range(1, 6)] for v, ms in zip(nav.VERSIONS, [100, 120], strict=True)}
    assert nav.metric(rows, "pan")["verdict"] == "PASS"
    row = rows["v023"][-1]
    row["sample"]["post_pan_pick_identity"] = False
    assert nav.metric(rows, "pan")["verdict"] == "FAIL"
    row["sample"]["post_pan_pick_identity"] = True
    row["sample"]["post_pan_pick_ms"] = 121
    assert nav.metric(rows, "pan")["verdict"] == "FAIL"
    for series in rows.values():
        for item in series:
            item["sample"]["post_pan_pick_ms"] = 2001
    assert nav.metric(rows, "pan")["verdict"] == "FAIL"
    row["sample"]["post_pan_pick_ms"] = float("nan")
    with pytest.raises(ValueError, match="invalid"):
        nav.metric(rows, "pan")
    row["pair"] = 4
    with pytest.raises(ValueError, match="duplicate"):
        nav.metric(rows, "pan")
    rows["v023"].pop()
    with pytest.raises(ValueError, match="missing"):
        nav.metric(rows, "pan")
