import hashlib
import json
from types import SimpleNamespace

import pytest

from tools.visual_parity import replay_transformed as replay


@pytest.mark.parametrize(
    ("generation", "dirty", "message"),
    [
        ({}, True, "product source is dirty"),
        ({}, False, "no clean stable product source receipt"),
        (
            {"product_source_start": {}, "product_source_clean_stable": False},
            False,
            "no clean stable",
        ),
        (
            {
                "product_source_clean_stable": True,
                "product_source_end": {"trees": {"src": "old"}},
            },
            False,
            "saved product trees differ",
        ),
    ],
)
def test_replay_refuses_unbound_product_state(
    tmp_path, monkeypatch, generation, dirty, message
):
    (tmp_path / "generation.json").write_text(json.dumps(generation))
    monkeypatch.setattr(
        replay.harness,
        "product_source_provenance",
        lambda: {"revision": "new", "trees": {"src": "new"}, "product_dirty": dirty},
    )
    with pytest.raises(ValueError, match=message):
        replay.load_replay(tmp_path)


def test_replay_preserves_previous_evidence(tmp_path):
    with pytest.raises(ValueError, match="must not overwrite"):
        replay.replay(tmp_path, tmp_path / "new", "h5-family-v3")


def test_interrupted_reset_keeps_matrix_and_replay_binding(tmp_path, monkeypatch):
    create = tmp_path / "source"
    create.mkdir()
    output = tmp_path / "replay"
    capture = SimpleNamespace(
        source=SimpleNamespace(original=create / "example.py"), width=400, height=300,
    )
    binding = SimpleNamespace(html_path=create / "candidate.html")
    provenance = {"current_product": {"revision": "test"}}
    monkeypatch.setattr(replay, "load_replay", lambda *a, **kw: ((capture,), (binding,), provenance))
    monkeypatch.setitem(replay.harness._BROWSER_POLICIES, "checkpoint-test", {
        "resize_target_fn": "checkpoint_resize", "dprs_fn": "checkpoint_dprs",
        "offline_gate": True, "identity_selector": "checkpoint_identity",
        "crop_box_provider": "checkpoint_crop",
    })
    monkeypatch.setattr(replay.browser_policies, "checkpoint_resize", lambda cap: ((600, 500), (500, 600)), raising=False)
    monkeypatch.setattr(replay.browser_policies, "checkpoint_dprs", lambda stem: (1,), raising=False)
    monkeypatch.setattr(replay.browser_policies, "checkpoint_identity", None, raising=False)
    monkeypatch.setattr(replay.browser_policies, "checkpoint_crop", None, raising=False)

    def matrix(*args, **kwargs):
        assert kwargs["checkpoint_provenance"] == provenance
        path = args[2]
        path.mkdir()
        (path / "browser-evidence.json").write_text('{"status":"UNVERIFIED"}')
        return {"status": {"status": "UNVERIFIED"}}

    def reset(*args, **kwargs):
        raise TimeoutError("reset teardown interrupted")

    monkeypatch.setattr(replay.transformed_browser, "run_matrix", matrix)
    monkeypatch.setattr(replay.transformed_browser, "verify_unmodified_doubleclick_reset", reset)
    with pytest.raises(TimeoutError, match="reset teardown"):
        replay.replay(create, output, "checkpoint-test")
    saved = json.loads((output / "replay-progress.json").read_text())
    assert saved["provenance"] == provenance
    assert saved["stage"] == "reset-running"
    assert saved["matrix_status"] == {"status": "UNVERIFIED"}
    assert saved["browser_evidence_sha256"] == replay.harness._sha_file(output / "browser/browser-evidence.json")
    assert saved["unmodified_doubleclick_reset"] is None and saved["scope_complete"] is False
    assert not (output / "replay.json").exists()


def test_runtime_refresh_refuses_python_or_example_changes(tmp_path, monkeypatch):
    (tmp_path / "generation.json").write_text(
        json.dumps(
            {
                "product_source_clean_stable": True,
                "product_source_end": {"revision": "old", "trees": {"src": "old"}},
            }
        )
    )
    monkeypatch.setattr(
        replay.harness,
        "product_source_provenance",
        lambda: {
            "revision": "new",
            "trees": {"src": "new"},
            "product_dirty": False,
        },
    )
    monkeypatch.setattr(
        replay.subprocess,
        "check_output",
        lambda *a, **k: "src/starplot/plots/base.py\n",
    )
    with pytest.raises(ValueError, match="beyond inline runtime scripts"):
        replay.load_replay(tmp_path, refresh_directory=tmp_path / "refresh")


@pytest.mark.parametrize(
    ("other_path", "approval", "error"),
    [
        ("src/starplot/cli.py", None, "beyond inline runtime scripts"),
        ("src/starplot/cli.py", "wrong", "reviewed export delta does not match"),
        ("src/starplot/plots/base.py", "exact", "beyond inline runtime scripts"),
        ("examples/map_orion.py", "exact", "beyond inline runtime scripts"),
        ("src/starplot/cli.py", "exact", "example sources changed"),
        ("src/starplot/interactive/web_export.py", "exact", "example sources changed"),
        ("src/starplot/interactive/plots.py", "wrong", "reviewed export delta does not match"),
        ("src/starplot/interactive/plots.py", "exact", "example sources changed"),
    ],
)
def test_runtime_refresh_requires_exact_reviewed_export_delta(
    tmp_path, monkeypatch, other_path, approval, error,
):
    (tmp_path / "generation.json").write_text(json.dumps({
        "product_source_clean_stable": True,
        "product_source_end": {"revision": "old", "trees": {"src": "old"}},
        # Passing the narrow delta guard must still reach ordinary provenance
        # validation; the digest is never an approval for the full artifact.
        "source_files_unchanged": False,
    }))
    monkeypatch.setattr(replay.harness, "product_source_provenance", lambda: {
        "revision": "new", "trees": {"src": "new"}, "product_dirty": False,
    })
    delta = b"reviewed publication-only diff"
    runtime = "src/starplot/interactive/assets/plotly-scene-adapter.js"

    def git_output(args, **kwargs):
        if "--name-only" in args:
            return f"{runtime}\n{other_path}\n"
        assert args[-1] == other_path
        return delta

    monkeypatch.setattr(replay.subprocess, "check_output", git_output)
    if approval == "exact":
        approval = hashlib.sha256(delta).hexdigest()
    with pytest.raises(ValueError, match=error):
        replay.load_replay(
            tmp_path, refresh_directory=tmp_path / "refresh",
            reviewed_export_delta_sha256=approval,
        )
