"""Independent SVG/HTML generators must share controlled random state."""

import json
import random
import sys

import numpy as np

from tools.visual_parity import harness


def test_generator_bootstrap_controls_seed_without_rewriting_example(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "PY", sys.executable)
    source = (
        '"""Example with a future import and ordinary script arguments."""\n'
        "from __future__ import annotations\n"
        "import json, random, sys\n"
        "import numpy as np\n"
        "print(json.dumps([random.random(), np.random.random(), sys.argv[0]]))\n"
    )
    script = tmp_path / "example.py"
    script.write_text(source, encoding="utf-8")
    results = []
    for index in range(2):
        log = tmp_path / f"generator-{index}.log"
        assert harness.run_script(script, tmp_path, log) == 0
        results.append(json.loads(log.read_text().splitlines()[0]))
    expected = [random.Random(0).random(), np.random.RandomState(0).random_sample(), str(script)]
    assert results == [expected, expected]
    assert script.read_text() == source
    assert harness.provenance(
        transport="inline", dpr=1, browser_version="fixture"
    )["generator_random_seed"] == 0
