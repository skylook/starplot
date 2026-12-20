"""Pure verdict logic for the visual-parity harness.

Separated from the browser driver so the failure gates themselves are
unit-testable: every forged ``results`` dict that violates a contract must
produce FAIL, and legitimate outcomes must produce PASS.  Nothing in this
module touches Playwright, the DOM, or the filesystem.

Contracts enforced here (T5 acceptance):

* Wrong identity, an empty click payload, missing post-navigation metadata,
  a failed initial render, a paint failure, or a pickable scene with no pick
  surface are all FAILs — never silently tolerated.
* ``expected_pickable`` comes from the scene manifest (business definition:
  any layer with ``interaction != "none"``), not from counting emitted
  events.  A scene the manifest says is interactive but that renders no
  pick surface FAILs; a scene with no interactive layers legitimately
  emits no events.
* Reset is checked on BOTH axes.
* Resize is checked against the declared contract (native exports pin
  ``layout.width``/``layout.height`` — the figure must keep its declared
  size) plus leaf alignment and identity resolution after the resize.
* Identity probes must match a real source row: exact match for isolated
  targets, or a verified neighbor inside the hit row's visible geometry
  (pointer-rounding tolerance) for dense scenes.

Verdict semantics (three distinct statements, kept separate on purpose):

* ``checks`` - automated render/interaction outcome (``judge``).
* ``evidence`` - whether the reference rasterizations and pixel diffs the
  review needs were actually produced and well-formed
  (``evidence_status``).  Missing or failed reference evidence makes the
  example ``UNVERIFIED`` - never a silent PASS.
* ``visual_acceptance`` - the human full-image / semantic-crop review the
  plan requires.  The harness records ``pending_human_review`` once all
  machine evidence exists; no uniform pixel threshold stands in for that
  review.
"""

from __future__ import annotations

import hashlib
import json
import math
import re

# Neighbour verification tolerance: marker radius plus the same slack the
# grid pick uses (see GRID_PICK_TOLERANCE_PX in plotly-scene-adapter.js).
NEIGHBOR_TOLERANCE_PX = 4.0


def scene_expectation(manifest: dict) -> dict:
    """Derive the business-level interaction contract from a scene manifest.

    ``manifest`` is the decoded ``starplot-manifest`` JSON.  A layer is
    interactive when its interaction policy is not ``"none"``; the union of
    its hover fields names the identity columns an event must carry.
    """
    layers = manifest.get("layers") or []
    interactive = [
        layer
        for layer in layers
        if isinstance(layer, dict) and layer.get("interaction", "none") != "none"
    ]
    fields = sorted(
        {field for layer in interactive for field in (layer.get("hover_fields") or [])}
    )
    return {
        "expected_pickable": bool(interactive),
        "identity_fields": fields,
        "interactive_layers": len(interactive),
        "layers": len(layers),
    }


def _payload_has_identity(payload, identity_fields):
    """True when a hover/click point payload carries real business identity.

    Optional business fields may legitimately be empty on a given row (e.g. a
    star without a Bayer designation), so the payload only needs enough
    non-empty values to identify the row - correctness of those values is
    judged separately by the exact/neighbor verification.
    """
    if payload is None:
        return False
    if isinstance(payload, dict):
        values = list(payload.values())
    elif isinstance(payload, (list, tuple)):
        values = list(payload)
    else:
        values = [payload]
    if not values:
        return False
    present = [v for v in values if v is not None and v != ""]
    threshold = 2 if len(identity_fields) >= 2 else 1
    return len(present) >= threshold


def _identity_verdict(probe: dict | None, identity_fields, label, failures):
    """Evaluate one probe record ({expected, actual, verification})."""
    if probe is None:
        failures.append(f"{label}: probe produced no event")
        return
    actual = probe.get("actual") or {}
    customdata = actual.get("customdata")
    if not _payload_has_identity(customdata, identity_fields):
        failures.append(f"{label}: event carries no identity payload")
        return
    verification = probe.get("verification") or {}
    match = verification.get("match")
    # native_within: the emitted payload resolves to a real trace row whose
    # screen position is inside hoverdistance — verified in-page against
    # live transforms, so it already carries its own geometry check.
    if match in ("exact", "native_nearest", "native_within"):
        return
    if match == "neighbor":
        distance = verification.get("distance_px")
        radius = verification.get("radius_px")
        if (
            distance is None
            or radius is None
            or not math.isfinite(distance)
            or distance > radius + NEIGHBOR_TOLERANCE_PX
        ):
            failures.append(
                f"{label}: neighbor hit not inside its visible geometry "
                f"(distance={distance}, radius={radius})"
            )
        return
    expected = (probe.get("expected") or {}).get("expected")
    failures.append(
        f"{label}: event identity does not resolve to a real source row "
        f"(expected={expected!r}, actual={customdata!r})"
    )


def _range_close(a, b):
    return (
        isinstance(a, (list, tuple))
        and isinstance(b, (list, tuple))
        and len(a) == len(b)
        and all(
            isinstance(x, (int, float))
            and isinstance(y, (int, float))
            and math.isfinite(x)
            and math.isfinite(y)
            and abs(x - y) < 1e-6
            for x, y in zip(a, b)
        )
    )


def judge(results: dict, expectation: dict) -> dict:
    """Turn a browser-phase result dict into a verdict.

    ``results`` is produced by ``harness.browser_phase``; ``expectation`` by
    ``scene_expectation`` (business definition) or an explicit override.
    Returns ``{"verdict": "PASS"|"FAIL", "failures": [...], "notes": [...]}``.
    """
    failures: list[str] = []
    notes: list[str] = []
    identity_fields = expectation.get("identity_fields") or []

    figure = results.get("figure") or {}
    if not figure.get("rendered"):
        failures.append("chart did not reach starplotRendered")
    if figure.get("err"):
        failures.append(f"render error surfaced: {figure['err']}")
    if results.get("render_incomplete"):
        failures.append(f"render incomplete: {results['render_incomplete']}")
    if results.get("console_errors"):
        failures.append(f"console errors: {results['console_errors'][:3]}")
    for key in sorted(results):
        if key.startswith("screenshot_error"):
            notes.append(f"{key}: {results[key]}")
    counts = results.get("counts") or {}
    if not counts.get("leaves"):
        failures.append("paint failure: zero native leaves rendered")

    pick_surfaces = (counts.get("pickTraces") or 0) + (counts.get("gridEntries") or 0)
    if expectation.get("expected_pickable"):
        if not pick_surfaces:
            failures.append(
                "manifest declares interactive layers but no pick surface was installed"
            )
        else:
            _identity_verdict(results.get("hover"), identity_fields, "hover", failures)
            click = results.get("click")
            if click is None or not _payload_has_identity(
                (click.get("actual") or {}).get("customdata"), identity_fields
            ):
                failures.append("click: empty or missing identity payload")
            else:
                _identity_verdict(click, identity_fields, "click", failures)
            _identity_verdict(
                results.get("hover_post_pan"),
                identity_fields,
                "post-pan hover",
                failures,
            )
            _identity_verdict(
                results.get("click_post_pan"),
                identity_fields,
                "post-pan click",
                failures,
            )
            _identity_verdict(
                results.get("click_post_zoom"),
                identity_fields,
                "post-zoom click",
                failures,
            )
            _identity_verdict(
                results.get("hover_post_resize"),
                identity_fields,
                "post-resize hover",
                failures,
            )
    elif pick_surfaces:
        notes.append("no interactive layers declared; pick surface present")
    else:
        notes.append("no interactive layers declared - legitimately no pick")

    pan = results.get("pan") or {}
    if not pan.get("moved"):
        failures.append("pan drag did not change the axis range")

    zoom = results.get("zoom") or {}
    if not zoom.get("zoomed_moved"):
        failures.append("wheel zoom did not change the axis range")
    if not _range_close(zoom.get("reset_x"), pan.get("before_x")):
        failures.append("double-click reset did not restore the x range")
    if not _range_close(zoom.get("reset_y"), pan.get("before_y")):
        failures.append("double-click reset did not restore the y range")

    resize = results.get("resize") or {}
    if not resize.get("stable"):
        failures.append(
            "figure size drifted under viewport resize (fixed-size layout "
            "must keep its declared size)"
        )
    if not resize.get("clip_preserved"):
        failures.append("axes clip lost under viewport resize")

    return {
        "verdict": "FAIL" if failures else "PASS",
        "failures": failures,
        "notes": notes,
    }


def evidence_status(
    *,
    reference_present: bool,
    reference_text: dict | None,
    diffs: dict,
    generator_rc: dict | None = None,
) -> dict:
    """Classify reference/diff evidence completeness.

    ``diffs`` maps a channel name ("cairo", "chrome") to the diff result
    dict or ``None`` when that channel did not run.  A channel result
    carrying an ``error`` or ``size_mismatch`` key is failed evidence, not
    a pixel verdict.  ``reference_text`` is the optional DOM-vs-source
    text comparison from the wrapper probe; ``None`` means the check did
    not run.  ``generator_rc`` maps ``"native"``/``"interactive"`` to the
    generator script's exit code; a non-zero code means generation did not
    run cleanly, so the artifacts it left behind are suspect even when
    they exist.
    """
    missing: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    if not reference_present:
        missing.append("native_svg_reference")
    for name, rc in (generator_rc or {}).items():
        if rc:
            failed.append(f"{name}_generator_rc={rc}")
    for name, result in diffs.items():
        if result == "skipped":
            skipped.append(f"{name}_diff")
        elif result is None:
            missing.append(f"{name}_diff")
        elif "error" in result:
            failed.append(f"{name}_diff: {result['error']}")
        elif "size_mismatch" in result:
            failed.append(f"{name}_diff: size mismatch {result['size_mismatch']}")
    if reference_text is not None and not reference_text.get("match", False):
        failed.append(
            "reference_text_mismatch: "
            f"{reference_text.get('mismatched', '?')} text nodes differ"
        )
    return {
        "complete": not missing and not failed,
        "missing": missing,
        "failed": failed,
        "skipped": skipped,
    }


_TRANSFORMED_STATES = {
    "initial",
    "pan",
    "wheel_zoom",
    "reset",
    "viewport_resize_fixed",
    "figure_resize_api",
    "resize_pan",
    "final_reset",
}
_ARTIFACT_ROLES = (
    "source_svg",
    "source_snapshot",
    "html",
    "reference_svg",
    "reference_sidecar",
    "source",
    "reference",
    "candidate",
    "diff",
)
_MOVE = {"pointermove", "mousemove"}
_DOWN = {"pointerdown", "mousedown"}
_UP = {"pointerup", "mouseup"}


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _positive_int(value):
    return type(value) is int and value > 0


def _vector(value, count, *, positive=False):
    return (
        isinstance(value, (list, tuple))
        and len(value) == count
        and all(_number(v) and (not positive or v > 0) for v in value)
    )


def _relative_path(value):
    return (
        _text(value)
        and not value.startswith(("/", "\\"))
        and not any(character in value for character in (":", "\\", "\x00"))
        and not any(ord(character) < 32 or ord(character) == 127 for character in value)
        and all(part not in ("", ".", "..") for part in value.split("/"))
    )


def _receipt_valid(value, *, pixels=None, png=False):
    if not isinstance(value, dict):
        return False
    size = value.get("pixel_size")
    return (
        _relative_path(value.get("relative_path"))
        and _sha(value.get("sha256"))
        and _positive_int(value.get("byte_length"))
        and value.get("validated") is True
        and "pixel_size" in value
        and (
            (size is None and not png)
            or (
                isinstance(size, (list, tuple))
                and len(size) == 2
                and all(_positive_int(v) for v in size)
                and (pixels is None or list(size) == list(pixels))
            )
        )
    )


def _json_equal(expected, observed):
    """Browser JSON numbers may widen, but booleans/null never coerce."""
    if _number(expected):
        return _number(observed) and expected == observed
    if type(expected) is not type(observed):
        return False
    if isinstance(expected, dict):
        return (
            all(isinstance(key, str) for key in expected)
            and expected.keys() == observed.keys()
            and all(
                _json_equal(value, observed[key]) for key, value in expected.items()
            )
        )
    if isinstance(expected, list):
        return len(expected) == len(observed) and all(
            _json_equal(a, b) for a, b in zip(expected, observed)
        )
    return (expected is None or type(expected) in (str, bool)) and expected == observed


def _content(value):
    if isinstance(value, dict):
        return any(_content(v) for v in value.values())
    if isinstance(value, list):
        return any(_content(v) for v in value)
    return value is not None and value != ""


def _physical_valid(events, *, xy=None):
    return isinstance(events, list) and all(
        isinstance(event, dict)
        and _text(event.get("type"))
        and event.get("is_trusted") is True
        and all(_number(event.get(k)) for k in ("timestamp", "clientX", "clientY"))
        and (
            xy is None
            or math.hypot(event["clientX"] - xy[0], event["clientY"] - xy[1]) <= 1
        )
        for event in events
    )


def _gesture(events, groups):
    kinds = {event["type"] for event in events}
    return all(kinds.intersection(group) for group in groups)


def _ground_negative_valid(record, target_id, route):
    if (not isinstance(record, dict) or record.get("target_id") != target_id
            or record.get("source_route") != route
            or record.get("hit_stack") != [[1, 1, 16], route]
            or not _vector(record.get("point"), 2)):
        return False
    for kind in ("hover", "click"):
        probe = record.get(kind)
        if not isinstance(probe, dict) or probe.get("emitted") != []:
            return False
        events = probe.get("physical")
        if not _physical_valid(events, xy=record["point"]):
            return False
        if kind == "hover" and not _gesture(events, [_MOVE]):
            return False
        if kind == "click" and not any(
            a["type"] in _DOWN and any(b["type"] in _UP and b["timestamp"] >= a["timestamp"]
                                       for b in events[i + 1:]) for i, a in enumerate(events)
        ):
            return False
    return True


def ground_occlusion_valid(record):
    """Require independent evidence that Horizon Gradient's ground hides M83."""
    return _ground_negative_valid(record, "m:83", [1, 1, 5, 0])


def ground_star_occlusion_valid(record):
    """V3's newly eligible fixed-source kappa Pav must also remain silent."""
    return _ground_negative_valid(record, "hip:93015", [1, 1, 10, 658])


def _selection_drag(events):
    for down_index, down in enumerate(events):
        if down["type"] not in _DOWN:
            continue
        for up_index in range(down_index + 1, len(events)):
            up = events[up_index]
            if (
                up["type"] in _UP
                and any(
                    event["type"] in _MOVE
                    for event in events[down_index + 1 : up_index]
                )
                and (down["clientX"], down["clientY"]) != (up["clientX"], up["clientY"])
            ):
                return True
    return False


def _marker_selection_valid(probe):
    event = probe["observed_event"]
    shape = event.get("shape")
    row = event.get("source_row")
    expected_row = probe["source_row_ordinal"]
    xy = event.get("xy")
    source_xy = probe.get("source_xy")
    if not (
        shape in ("box", "lasso")
        and type(row) is int and row >= 0 and (expected_row is None or expected_row == row)
        and type(event.get("count")) is int and event["count"] == 1
        and _vector(xy, 2) and _vector(source_xy, 2) and math.dist(xy, source_xy) <= 0.01
        and probe.get("metadata_source") in ("grid-trace", "manifest-hover-fields", "hovertemplate")
        and _json_equal(probe.get("selected_expected_rows"), [probe["expected_metadata"]])
        and _json_equal(probe.get("selected_observed_rows"), [probe["observed_metadata"]])
    ):
        return False
    events = [e for e in probe["physical_events"] if e["type"].startswith("pointer")]
    if (len(events) < 3 or events[0]["type"] != "pointerdown" or events[-1]["type"] != "pointerup"
            or any(e["type"] != "pointermove" for e in events[1:-1])
            or any(e.get("shiftKey") is not (shape == "box") or e.get("altKey") is not (shape == "lasso")
                   for e in events)):
        return False
    x, y = probe["expected_css"]
    points = [(e["clientX"], e["clientY"]) for e in events]
    if shape == "box":
        (x0, y0), (x1, y1) = points[0], points[-1]
        return min(x0, x1) < x < max(x0, x1) and min(y0, y1) < y < max(y0, y1)
    # Ray crossing also rejects a line or lasso missing the intended marker.
    return sum(
        (ay > y) != (by > y) and x < ax + (bx-ax)*(y-ay)/(by-ay)
        for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1])
    ) % 2 == 1


def _cell_key_valid(key):
    return (
        isinstance(key, tuple)
        and len(key) == 5
        and _text(key[0])
        and type(key[1]) is int
        and key[1] >= 0
        and _text(key[2])
        and type(key[3]) is int
        and key[3] in (1, 2)
        and isinstance(key[4], str)
        and key[4] in _TRANSFORMED_STATES
    )


def _transformed_cell_errors(cell, *, marker_selection=False, require_ground_star=False):
    """Validate only receipt structure/bindings; never claim file authenticity."""
    errors = []
    key = cell["key"]
    state, dpr = key[4], key[3]
    artifacts = cell.get("artifacts")
    frame = cell.get("frame")
    observation = cell.get("observation")
    operation = cell.get("operation")
    if not all(
        isinstance(value, dict) for value in (artifacts, frame, observation, operation)
    ):
        return ["artifacts/frame/observation/operation missing or malformed"]
    size = frame.get("canvas_css")
    if not (_vector(size, 2, positive=True) and all(_positive_int(v) for v in size)):
        return ["canvas_css malformed"]
    pixels = [v * dpr for v in size]
    for role in _ARTIFACT_ROLES:
        png = role in ("source", "reference", "candidate", "diff")
        receipt = artifacts.get(role)
        if not _receipt_valid(receipt, pixels=pixels if png else None, png=png):
            errors.append(f"artifact {role} missing or malformed")
        elif not png and receipt["pixel_size"] is not None:
            errors.append(f"artifact {role} must not declare PNG dimensions")
    for field, role in (
        ("source_svg_sha256", "source_svg"),
        ("source_snapshot_sha256", "source_snapshot"),
        ("html_sha256", "html"),
        ("reference_artifact_sha256", "reference_svg"),
    ):
        receipt = artifacts.get(role)
        if (
            not _sha(cell.get(field))
            or not isinstance(receipt, dict)
            or cell.get(field) != receipt.get("sha256")
        ):
            errors.append(f"{field} binding mismatch")
    if type(frame.get("dpr")) is not int or frame["dpr"] != dpr:
        errors.append("frame DPR mismatch")
    if frame.get("paper_policy_id") not in (
        "raw-initial-v1",
        "integer-fixture-v1",
        "raw-figure-target-v1",
    ) or (
        state in ("figure_resize_api", "resize_pan")
        and frame.get("paper_policy_id") == "raw-initial-v1"
    ):
        errors.append("paper policy unsupported for state")
    for name in ("figure_clip_css", "axes_box_source_css", "axes_box_observed_css"):
        box = frame.get(name)
        if not _vector(box, 4) or not all(v > 0 for v in box[2:]):
            errors.append(f"frame {name} malformed")
    padding = frame.get("padding_css")
    if not _vector(padding, 4) or any(v < 0 for v in padding):
        errors.append("padding_css malformed")
    clip = frame.get("figure_clip_css")
    if _vector(clip, 4) and all(value > 0 for value in clip[2:]):
        x, y, width, height = clip
        expected_padding = [y, size[0] - x - width, size[1] - y - height, x]
        if any(value < 0 for value in expected_padding):
            errors.append("figure clip exceeds common canvas")
        if (
            not _vector(padding, 4)
            or not _vector(expected_padding, 4)
            or not _range_close(padding, expected_padding)
        ):
            errors.append("transparent padding does not describe figure clip")
    if not _json_equal(
        frame.get("axes_box_source_css"), frame.get("axes_box_observed_css")
    ):
        errors.append("source/observed axes geometry mismatch")
    for name in ("x_range", "y_range"):
        value = observation.get(name)
        if not _vector(value, 2) or value[0] >= value[1]:
            errors.append(f"{name} nonfinite or unordered")
    layout = observation.get("layout_css")
    actual_size = (
        [layout.get("width"), layout.get("height")]
        if isinstance(layout, dict)
        else None
    )
    if not _vector(actual_size, 2, positive=True):
        errors.append("actual layout dimensions malformed")
    elif any(actual > canvas for actual, canvas in zip(actual_size, size)):
        errors.append("actual figure exceeds common canvas")
    for name in ("figure_box", "interaction_box"):
        box = observation.get(name)
        if not isinstance(box, dict) or not all(
            _number(box.get(k)) for k in ("x", "y", "width", "height")
        ):
            errors.append(f"{name} malformed")
        elif box["width"] <= 0 or box["height"] <= 0:
            errors.append(f"{name} empty")
        elif name == "figure_box" and (
            not _vector(actual_size, 2)
            or not _range_close([box["width"], box["height"]], actual_size)
        ):
            errors.append("stale figure dimensions")
    if not _vector(observation.get("viewport_css"), 2, positive=True) or not _vector(
        observation.get("scroll_css"), 2
    ):
        errors.append("viewport/scroll malformed")
    times = [observation.get(k) for k in ("operation_start", "afterplot", "stable_at")]
    if not all(_number(v) for v in times) or times != sorted(times):
        errors.append("observation timestamps malformed")
    events = operation.get("physical_events")
    if operation.get("name") != state or not _physical_valid(events):
        errors.append("operation or trusted physical events malformed")
    else:
        groups = (
            [_MOVE, _DOWN, _UP]
            if state in ("pan", "resize_pan")
            else [{"wheel"}]
            if state == "wheel_zoom"
            else [{"dblclick"}, _DOWN, _UP]
            if state in ("reset", "final_reset")
            else []
        )
        if not _gesture(events, groups):
            errors.append("required trusted gesture missing")
    start, end = operation.get("start"), operation.get("end")
    if not _number(start) or not _number(end) or start > end or start != times[0]:
        errors.append("operation timestamps malformed")
    plotly_events = operation.get("plotly_events")
    if not isinstance(plotly_events, list) or not all(
        isinstance(event, dict)
        and _text(event.get("type"))
        and _number(event.get("timestamp"))
        for event in plotly_events
    ):
        errors.append("Plotly event receipts malformed")
    elif state in ("reset", "final_reset") and not any(
        event["type"] == "plotly_doubleclick" for event in plotly_events
    ):
        errors.append("reset doubleclick event missing")
    requested = operation.get("requested_css")
    if "requested_css" not in operation or (
        requested is not None and not _vector(requested, 2, positive=True)
    ):
        errors.append("requested_css malformed")
    elif state == "figure_resize_api":
        if not _json_equal(requested, actual_size):
            errors.append("true figure resize target missing or stale")
        if not _vector(clip, 4) or not _json_equal(clip[2:], actual_size):
            errors.append("true figure resize clip stale")
    crops = cell.get("crops")
    if not isinstance(crops, dict) or not crops:
        errors.append("semantic crops missing")
        crops = {}
    snapshot = artifacts.get("source_snapshot")

    def source_absent(category):
        crop = crops.get(category)
        return (
            isinstance(crop, dict)
            and crop.get("status") == "source_absent"
            and _text(crop.get("reason"))
            and crop.get("evidence") == snapshot
            and _receipt_valid(snapshot)
        )

    for category, crop in crops.items():
        if not _text(category) or not isinstance(crop, dict):
            errors.append("semantic crop malformed")
        elif crop.get("status") == "source_absent":
            if not source_absent(category):
                errors.append(f"crop {category} source absence unproven")
        elif crop.get("status") == "present":
            routes = crop.get("source_routes")
            receipts = [crop.get(role) for role in ("candidate", "reference", "diff")]
            if (
                not isinstance(routes, list)
                or not routes
                or not all(_text(route) for route in routes)
                or not all(_receipt_valid(r, png=True) for r in receipts)
                or len(
                    {
                        tuple(r["pixel_size"])
                        for r in receipts
                        if _receipt_valid(r, png=True)
                    }
                )
                != 1
            ):
                errors.append(f"crop {category} receipts malformed")
        else:
            errors.append(f"crop {category} missing/blocked status")
    external = cell.get("external_requests")
    if external:
        errors.append("external requests detected")
    resources = cell.get("resources")
    if not isinstance(resources, list) or not resources:
        errors.append("resources missing")
        resources = []
    resource_bodies = {"candidate": {}, "reference": {}}
    sides = set()
    for resource in resources:
        if (
            not isinstance(resource, dict)
            or resource.get("side") not in ("candidate", "reference")
            or not _text(resource.get("url"))
            or type(resource.get("status")) is not int
            or resource["status"] != 200
            or not _sha(resource.get("sha256"))
            or not _positive_int(resource.get("byte_length"))
            or not _relative_path(resource.get("body_path"))
            or "request_failure" not in resource
            or resource["request_failure"] is not None
            or "integrity_declared" not in resource
            or "integrity_match" not in resource
            or (
                resource["integrity_match"] is not None
                and type(resource["integrity_match"]) is not bool
            )
            or (
                resource["integrity_declared"] is not None
                and (
                    not _text(resource["integrity_declared"])
                    or resource.get("integrity_match") is not True
                )
            )
        ):
            errors.append("resource body/integrity receipt malformed")
            continue
        sides.add(resource["side"])
        expected_method = (
            "inline-css" if resource["url"].startswith("data:sha256/") else "network-font"
        )
        digest = resource["sha256"] if resource.get("body_source") == expected_method else None
        resource_bodies[resource["side"]].setdefault(resource["url"], set()).add(digest)
    if sides != {"candidate", "reference"}:
        errors.append("candidate/reference resources incomplete")
    fonts = cell.get("fonts")
    if not isinstance(fonts, list) or (not fonts and not source_absent("fonts")):
        errors.append("source font evidence missing")
    else:
        font_keys = set()
        for font in fonts:
            if (
                not isinstance(font, dict)
                or not _text(font.get("family"))
                or type(font.get("weight")) is not int
                or not 1 <= font["weight"] <= 1000
                or font.get("style") not in ("normal", "italic", "oblique")
                or not _sha(font.get("source_sha256"))
                or font.get("loaded") is not True
                or font.get("candidate_loaded") is not True
                or font["source_sha256"] != font.get("resource_sha256")
                or font["source_sha256"] != font.get("candidate_sha256")
                or not _text(font.get("reference_url"))
                or not _text(font.get("candidate_url"))
                or resource_bodies["reference"].get(font["reference_url"]) != {font["source_sha256"]}
                or resource_bodies["candidate"].get(font["candidate_url"]) != {font["source_sha256"]}
            ):
                errors.append("candidate/reference font variant body mismatch or not loaded")
                continue
            key = (font["family"].casefold(), font["weight"], font["style"])
            if key in font_keys:
                errors.append("duplicate font variant receipt")
            font_keys.add(key)
    capability = cell.get("capability")
    if not isinstance(capability, dict) or capability.get("surface") not in (
        "html",
        "figure",
    ):
        errors.append("capability surface unknown")
        capability = {}
    for name in (
        "navigation",
        "hover",
        "click",
        "selection",
        "figure_resize_api",
        "viewport_resize_fixed",
    ):
        claim = capability.get(name)
        if (
            not isinstance(claim, dict)
            or claim.get("status") not in ("supported", "unsupported", "not_applicable")
            or not isinstance(claim.get("reason"), str)
            or (claim["status"] != "supported" and not _text(claim["reason"]))
            or not isinstance(claim.get("evidence"), list)
            or not claim["evidence"]
            or not all(_receipt_valid(r) for r in claim["evidence"])
        ):
            errors.append(f"capability {name} unknown or unproven")
        elif (
            name in ("navigation", "figure_resize_api", "viewport_resize_fixed")
            and claim["status"] != "supported"
        ):
            errors.append(f"capability {name} cannot fill required state")
        elif (
            name in ("hover", "click")
            and claim["status"] != "supported"
            and not (claim["status"] == "not_applicable" and source_absent("identity"))
        ):
            errors.append(f"capability {name} source absence unproven")
    identity = cell.get("identity")
    if cell["key"][0] == "examples/horizon_gradient.py" and not ground_occlusion_valid(
        cell.get("ground_occlusion")
    ):
        errors.append("Horizon Gradient ground occlusion not independently confirmed")
    if cell["key"][0] == "examples/horizon_gradient.py" and (
        require_ground_star or "ground_star_occlusion" in cell
    ) and not ground_star_occlusion_valid(cell.get("ground_star_occlusion")):
        errors.append("Horizon Gradient ground star occlusion not independently confirmed")
    if not isinstance(identity, list) or (
        not identity and not source_absent("identity")
    ):
        errors.append("source-chosen identity probes missing")
        identity = []
    target_events = {}
    target_metadata = {}
    selection = False
    selection_claim = capability.get("selection")
    gestures = {}
    if marker_selection:
        count = selection_claim.get("source_markers") if isinstance(selection_claim, dict) else None
        if (type(count) is not int or count < 0 or selection_claim.get("status") != (
                "supported" if count else "not_applicable")):
            errors.append("marker selection capability missing or inconsistent")
    selection_supported = (
        isinstance(selection_claim, dict)
        and selection_claim.get("status") == "supported"
    )
    for probe in identity:
        if not isinstance(probe, dict):
            errors.append("identity probe malformed")
            continue
        ordinal_ok = all(
            name in probe
            and (probe[name] is None or (type(probe[name]) is int and probe[name] >= 0))
            for name in ("source_metadata_ordinal", "source_row_ordinal")
        )
        expected = probe.get("expected_metadata")
        observed_event = probe.get("observed_event")
        kind = observed_event.get("type") if isinstance(observed_event, dict) else None
        xy, physical = probe.get("expected_css"), probe.get("physical_events")
        if (
            not _text(probe.get("source_route"))
            or not ordinal_ok
            or not isinstance(expected, dict)
            or not _content(expected)
            or not (identity_metadata_matches(probe) if marker_selection or kind in ("hover", "click")
                    else _json_equal(expected, probe.get("observed_metadata")))
            or probe.get("match") != "exact"
            or not _vector(xy, 2)
            or not _physical_valid(
                physical, xy=xy if kind != "selection" and _vector(xy, 2) else None
            )
            or not isinstance(observed_event, dict)
            or observed_event.get("trusted") is not True
            or kind not in ("hover", "click", "selection")
        ):
            errors.append("identity source row/types/trust mismatch")
            continue
        groups = (
            [_MOVE]
            if kind == "hover"
            else [_DOWN, _UP]
            if kind == "click"
            else [_MOVE, _DOWN, _UP]
        )
        if not _gesture(physical, groups):
            errors.append("identity trusted gesture missing")
        if kind == "selection":
            if not _selection_drag(physical):
                errors.append("selection trusted spatial drag missing")
            if marker_selection:
                shape = observed_event.get("shape")
                if not selection_supported or not _marker_selection_valid(probe) or shape in gestures:
                    errors.append("selection gesture or source row mismatch")
                    continue
                gestures[shape] = probe
                selection = True
                continue
            expected_rows = probe.get("selected_expected_rows")
            selection = (
                isinstance(expected_rows, list)
                and bool(expected_rows)
                and all(
                    isinstance(row, dict) and _content(row) for row in expected_rows
                )
                and _json_equal(expected_rows, probe.get("selected_observed_rows"))
            )
            if not selection or not selection_supported:
                errors.append("selection rows unsupported or mismatched")
        else:
            target = (
                probe["source_route"],
                probe["source_metadata_ordinal"],
                probe["source_row_ordinal"],
            )
            seen = target_events.setdefault(target, set())
            if target in target_metadata and not _json_equal(
                target_metadata[target], [expected, probe.get("source_optional_fields")]
            ):
                errors.append("hover/click source metadata disagree")
            target_metadata[target] = [expected, probe.get("source_optional_fields")]
            if kind in seen:
                errors.append("duplicate identity probe")
            seen.add(kind)
    if (not target_events and not source_absent("identity")) or any(
        kinds != {"hover", "click"} for kinds in target_events.values()
    ):
        errors.append("hover/click pair missing for source target")
    if selection_supported and not selection:
        errors.append("supported selection evidence missing")
    if marker_selection and selection_supported:
        if set(gestures) != {"box", "lasso"}:
            errors.append("both marker selection gestures required")
        else:
            box, lasso = gestures["box"], gestures["lasso"]
            keys = ("source_route", "source_metadata_ordinal", "source_row_ordinal")
            target = tuple(box[k] for k in keys)
            if (not _json_equal(target_metadata.get(target), [box["expected_metadata"], box.get("source_optional_fields")])
                    or any(not _json_equal(box[k], lasso[k]) for k in (*keys, "source_xy", "expected_metadata", "expected_css"))
                    or box["observed_event"]["source_row"] != lasso["observed_event"]["source_row"]):
                errors.append("selection source target differs across gestures")
    if "error" not in cell or cell["error"] is not None:
        errors.append("reference blocked or cell error")
    return errors


def identity_metadata_matches(probe: dict) -> bool:
    """Compare raw event payloads, allowing only attested star text padding."""
    expected = probe.get("expected_metadata")
    observed = probe.get("observed_metadata")
    if not isinstance(expected, dict) or not isinstance(observed, dict):
        return False
    if _json_equal(expected, observed):
        return True
    optional = probe.get("source_optional_fields")
    extras = observed.keys() - expected.keys()
    return (
        expected.get("type") == "star"
        and _text(expected.get("object_id"))
        and probe.get("metadata_source") in (
            "grid-trace", "manifest-hover-fields", "hovertemplate",
        )
        and isinstance(optional, list)
        and all(name in ("name", "bayer") and name not in expected for name in optional)
        and extras <= set(optional)
        and all(observed[name] == "" for name in extras)
        and _json_equal(expected, {k: v for k, v in observed.items() if k not in extras})
    )


def source_optional_fields_verified(cells, snapshot_bytes) -> bool:
    """Rebind padding claims to original rows and same-call field witnesses."""
    claims = [(cell, probe) for cell in cells if isinstance(cell, dict)
              for probe in (cell.get("identity") if isinstance(cell.get("identity"), list) else [])
              if isinstance(probe, dict) and probe.get("source_optional_fields")]
    if not claims:
        return True
    if not isinstance(snapshot_bytes, bytes) or any(
        not _cell_key_valid(cell.get("key")) for cell, _ in claims
    ):
        return False
    digest = hashlib.sha256(snapshot_bytes).hexdigest()
    if any(cell.get("source_snapshot_sha256") != digest for cell, _ in claims):
        return False
    try:
        source = json.loads(snapshot_bytes)
    except (UnicodeError, ValueError):
        return False
    if not isinstance(source, list):
        return False

    def batch(node):
        call = node.get("source_call")
        meta = node.get("metadata")
        if (isinstance(meta, dict) and meta.get("type") == "star"
                and isinstance(call, dict) and call.get("method") == "_emit_marker_batch"
                and type(call.get("ordinal")) is int):
            return call["ordinal"]
        return None

    for ordinal in {cell["key"][1] for cell, _ in claims}:
        captures = [s for s in source if isinstance(s, dict) and s.get("ordinal") == ordinal]
        if len(captures) != 1 or not isinstance(captures[0].get("nodes"), list):
            return False
        routes = {}
        fields = {}
        relevant = [p for c, p in claims if c["key"][1] == ordinal]
        wanted = {p.get("source_route") for p in relevant if _text(p.get("source_route"))}
        for node in captures[0]["nodes"]:
            if not isinstance(node, dict) or batch(node) is None:
                continue
            fields.setdefault(batch(node), set()).update({"name", "bayer"} & node["metadata"].keys())
            if isinstance(node.get("route"), list):
                route = str(tuple(node["route"]))
                if route in wanted:
                    if route in routes:
                        return False
                    routes[route] = node
        for probe in relevant:
            node = routes.get(probe.get("source_route")) if _text(probe.get("source_route")) else None
            if (node is None or not _json_equal(node["metadata"], probe.get("expected_metadata"))
                    or not _json_equal(node.get("metadata_ordinal"), probe.get("source_metadata_ordinal"))
                    or not _json_equal(node.get("row_ordinal"), probe.get("source_row_ordinal"))
                    or probe["source_optional_fields"] != sorted(fields[batch(node)] - node["metadata"].keys())):
                return False
    return True


def transformed_evidence_status(
    records: dict, required_cells: tuple, *, inventory_sha256: str, source_snapshot_bytes=None
) -> dict:
    """Classify a declared local matrix without filesystem/browser access.

    Receipt bytes and source authenticity are later harness responsibilities.
    Local structural completeness never proves global Goal B or human approval.
    """
    missing, failed = [], []
    required_valid = (
        isinstance(required_cells, tuple)
        and bool(required_cells)
        and all(_cell_key_valid(key) for key in required_cells)
    )
    if not required_valid or (
        required_valid and len(set(required_cells)) != len(required_cells)
    ):
        failed.append("required_cells malformed or duplicated")
        required_cells = ()
    if (
        not isinstance(records, dict)
        or not _sha(inventory_sha256)
        or records.get("inventory_sha256") != inventory_sha256
        or records.get("scope_kind") != "local"
        or not isinstance(records.get("cells"), list)
    ):
        failed.append("inventory/local scope malformed or mismatched")
        cells = []
    else:
        cells = records["cells"]
    if not source_optional_fields_verified(cells, source_snapshot_bytes):
        failed.append("source optional metadata is not bound to the captured batch")
    contract = records.get("selection_contract") if isinstance(records, dict) else None
    marker_selection = contract == "source-marker-gestures-v1"
    if contract is not None and not marker_selection:
        failed.append("unknown selection contract")
    # Older v2 receipts had only the separately pinned M83 control and no
    # selector field. Never retroactively invalidate those. For v3, either
    # the selector declaration or recorded sparse metadata requires kappa
    # Pav's additional no-event evidence in every Horizon state.
    require_ground_star = isinstance(records, dict) and records.get("identity_selector") == "bounded-stratified-v3"
    require_ground_star |= any(
        isinstance(cell, dict) and isinstance(cell.get("identity"), list)
        and any(isinstance(probe, dict) and probe.get("source_optional_fields") for probe in cell["identity"])
        for cell in cells
    )
    marker_counts = {}
    by_key = {}
    bindings = {}
    targets = {}
    source_fonts = {}
    for cell in cells:
        if not isinstance(cell, dict) or not _cell_key_valid(cell.get("key")):
            failed.append("cell key malformed or unsupported")
            continue
        key = cell["key"]
        if key in by_key:
            failed.append(f"{key}: duplicate cell")
        by_key[key] = cell
        if key not in required_cells:
            failed.append(f"{key}: unmatched output/state")
        capability = cell.get("capability")
        selection = capability.get("selection") if isinstance(capability, dict) else None
        if isinstance(selection, dict) and "source_markers" in selection:
            if not marker_selection:
                failed.append(f"{key}: marker selection contract missing")
            count = selection["source_markers"]
            if marker_counts.setdefault(key[:2], count) != count:
                failed.append(f"{key}: source marker inventory changed")
        failed.extend(f"{key}: {reason}" for reason in _transformed_cell_errors(cell, marker_selection=marker_selection, require_ground_star=require_ground_star))
        for field, group in (
            ("source_svg_sha256", key[:2]),
            ("source_snapshot_sha256", key[:2]),
            ("html_sha256", key[:3]),
        ):
            binding_key = (group, field)
            value = cell.get(field)
            if binding_key in bindings and bindings[binding_key] != value:
                failed.append(f"{key}: inconsistent {field}")
            bindings[binding_key] = value
        fonts = cell.get("fonts")
        if isinstance(fonts, list):
            variants = sorted(
                ([f.get(k) for k in ("family", "weight", "style", "source_sha256")]
                 for f in fonts if isinstance(f, dict)),
                key=repr,
            )
            group = key[:2]
            if group in source_fonts and not _json_equal(source_fonts[group], variants):
                failed.append(f"{key}: source font inventory changed/dropped")
            source_fonts[group] = variants
        probes = cell.get("identity")
        if isinstance(probes, list):
            inventory = [
                (
                    p.get("source_route"),
                    p.get("source_metadata_ordinal"),
                    p.get("source_row_ordinal"),
                    p.get("expected_metadata"),
                    p.get("source_optional_fields"),
                )
                for p in probes
                if isinstance(p, dict)
                and isinstance(p.get("observed_event"), dict)
                and p["observed_event"].get("type") == "hover"
            ]
            group = key[:2]
            # List order is irrelevant, but source route and row multiplicity are not.
            inventory.sort(key=lambda item: repr(item[:3]))
            if group in targets and not _json_equal(
                targets[group], [list(row) for row in inventory]
            ):
                failed.append(f"{key}: source target inventory changed/dropped")
            targets[group] = [list(row) for row in inventory]
    for key in required_cells:
        if key not in by_key:
            missing.append(f"{key}: missing state cell")
    for key, cell in by_key.items():
        initial = by_key.get((*key[:4], "initial"))
        if (
            initial is None
            or not isinstance(cell.get("observation"), dict)
            or not isinstance(initial.get("observation"), dict)
        ):
            continue
        state = key[4]
        size, initial_size = (
            cell["observation"].get("layout_css"),
            initial["observation"].get("layout_css"),
        )
        if state == "viewport_resize_fixed" and not _json_equal(size, initial_size):
            failed.append(f"{key}: viewport resize changed fixed figure")
        if state == "figure_resize_api" and _json_equal(size, initial_size):
            failed.append(
                f"{key}: viewport-only record cannot prove true figure resize"
            )
    complete = bool(required_cells) and not missing and not failed
    return {
        "scope_complete": complete,
        "scope_kind": "local",
        "required_cells": required_cells,
        "goal_b_complete": False,
        "missing": missing,
        "failed": failed,
        "status": "pending_human_review" if complete else "UNVERIFIED",
    }


def merge_verdict(
    render_verdict: dict, evidence: dict, *, transformed_evidence: dict | None = None
) -> dict:
    """Combine the automated check verdict with evidence completeness.

    Render/interaction failures still produce ``FAIL``.  When the checks
    pass but reference or diff evidence is missing or malformed the
    example is ``UNVERIFIED`` rather than ``PASS`` - the automated checks
    cannot stand in for the missing visual comparison.  Visual
    acceptance is tracked as its own field so a machine PASS is never
    read as human sign-off.
    """
    goal_b_evidence = (
        transformed_evidence
        if isinstance(transformed_evidence, dict)
        else {
            "scope_complete": False,
            "goal_b_complete": False,
            "missing": ["source_transformed_states"],
            "failed": [],
        }
    )
    local_complete = (
        goal_b_evidence.get("scope_complete") is True
        and goal_b_evidence.get("goal_b_complete") is False
        and goal_b_evidence.get("missing") == []
        and goal_b_evidence.get("failed") == []
        and goal_b_evidence.get("status") == "pending_human_review"
    )
    checks_pass = render_verdict.get("verdict") == "PASS"
    if not checks_pass:
        verdict = "FAIL"
        acceptance = "blocked_by_failures"
    elif evidence.get("complete") is not True or not local_complete:
        verdict = "UNVERIFIED"
        acceptance = "not_evaluable"
    else:
        verdict = "UNVERIFIED"
        acceptance = "pending_human_review"
    return {
        "verdict": verdict,
        "checks": {
            "render": render_verdict.get("verdict"),
            "failures": render_verdict.get("failures") or [],
        },
        "evidence": evidence,
        "goal_b_evidence": goal_b_evidence,
        "visual_acceptance": {
            "status": acceptance,
            "method": "human_full_image_and_semantic_crops",
        },
        "notes": render_verdict.get("notes") or [],
    }
