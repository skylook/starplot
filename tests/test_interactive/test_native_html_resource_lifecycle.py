"""Real native-HTML test resources are closed by normal pytest teardown."""

import os
import subprocess
import sys
from pathlib import Path


def test_real_native_html_tests_close_their_ephemeris_files():
    root = Path(__file__).resolve().parents[2]
    program = """
import json
import sys

# Keep the host's optional readline extension out of this isolated probe.
sys.modules["readline"] = None

import pytest
from starplot.plots import base

original_load = base.load
resources = []

def observed_load(*args, **kwargs):
    kernel = original_load(*args, **kwargs)
    file = kernel.spk.daf.file
    resources.append((kernel, file, file.closed))
    return kernel

base.load = observed_load
try:
    status = pytest.main([
        "tests/test_interactive/test_native_html.py::test_public_true_size_dso_polygon_exports_identity_html",
        "tests/test_interactive/test_native_html.py::test_preflight_counts_repeated_path_instances_before_identity_scan",
        "tests/test_interactive/test_native_html.py::test_public_true_size_dso_path_row_budget_refuses_before_artifact",
        "-q", "-p", "no:cacheprovider",
    ])
    records = [
        {
            "file": file.name,
            "closed_before_test": closed_before_test,
            "closed_after_pytest": file.closed,
        }
        for kernel, file, closed_before_test in resources
    ]
    print(json.dumps({"tests_exit": int(status), "kernels": records}, indent=2))
    assert status == pytest.ExitCode.OK, status
    assert len(records) == 3, records
    assert all(not record["closed_before_test"] for record in records), records
    assert all(record["closed_after_pytest"] for record in records), records
finally:
    base.load = original_load
    # Even a failing regression must not leave its retained real kernels open.
    for kernel, file, closed_before_test in resources:
        kernel.close()
"""
    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=root,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                filter(None, (str(root / "src"), os.environ.get("PYTHONPATH")))
            ),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, (
        f"Real native-HTML resource probe failed.\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
