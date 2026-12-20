import hashlib
import json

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
