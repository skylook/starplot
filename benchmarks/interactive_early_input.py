"""Fail-closed early-input evidence for the interactive benchmark.

This module deliberately knows nothing about the benchmark's identity oracle.
It only establishes that one *trusted* CDP mouse gesture reached the page,
was handled, emitted a Plotly event, and did so before the native pick grid
finished warming.  The caller owns source-row expectation and comparison.
"""

from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

EARLY_INPUT_INIT_SCRIPT = r"""
(() => {
  if (window.__starplotEarlyInput) return;

  const state = window.__starplotEarlyInput = {
    armed: null,
    input: null,
    event: null,
    attached: false,
  };
  const now = () => (globalThis.performance ? performance.now() : Date.now());
  const finite = (value) => {
    if (value === null || value === undefined) return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  };
  const chart = () => document.getElementById("starplot-chart");
  const snapshot = () => {
    const gd = chart();
    const pick = gd && gd._starplotGridPick;
    const entries = pick && Array.isArray(pick.entries) ? pick.entries : [];
    const layers = Object.create(null);
    if (window.__starplotEarlyConfig?.targetLayerReadiness) {
      for (const entry of entries) {
        if (!entry || entry.kind === "path" || typeof entry.layerId !== "string") continue;
        const counts = layers[entry.layerId] ??= [0, 0];
        counts[0] += 1;
        if (entry.grid) counts[1] += 1;
      }
    }
    return {
      indexBuilt: entries.some((entry) => entry && entry.grid),
      warmedAt: pick ? finite(pick.warmedAt) : null,
      layers,
    };
  };
  const eventTimestamp = (event) => {
    const raw = finite(event && event.timeStamp);
    if (raw === null) return null;
    // CDP accepts TimeSinceEpoch.  Chromium can preserve that epoch value in
    // DOM Event.timeStamp, while ordinary trusted inputs use the performance
    // clock directly.  Normalize both to the page clock before comparing.
    if (raw > 1e11 && globalThis.performance && finite(performance.timeOrigin) !== null) {
      return raw - performance.timeOrigin;
    }
    return raw;
  };
  const rememberInput = (kind, event) => {
    const arm = state.armed;
    if (!arm || arm.kind !== kind || state.input) return;
    const grid = snapshot();
    state.input = {
      kind,
      dispatch_at_ms: eventTimestamp(event),
      handler_started_at_ms: now(),
      index_built_at_handler: grid.indexBuilt,
      warmed_at_handler_ms: grid.warmedAt,
      input_trusted: event.isTrusted === true,
      target_layers_at_handler: grid.layers,
    };
  };
  document.addEventListener("pointermove", (event) => rememberInput("hover", event), true);
  // Plotly may emit from its mouseup handler, before DOM click exists.
  document.addEventListener("mouseup", (event) => rememberInput("click", event), true);

  const capture = (kind) => (event) => {
    if (!state.input || state.input.kind !== kind || state.event) return;
    const point = event && Array.isArray(event.points) ? event.points[0] : null;
    const pointIndex = point ? (point.pointIndex ?? point.pointNumber ?? null) : null;
    const meta = point && point.data && point.data.meta;
    const sourceRows = meta && meta.starplot_source_rows;
    const sourceRow = Number.isInteger(pointIndex) && sourceRows
      ? sourceRows[pointIndex] ?? null : null;
    state.event = {
      type: kind,
      layerId: meta ? meta.starplot_layer_id ?? null : null,
      sourceRow,
      pointIndex,
      x: point ? point.x ?? null : null,
      y: point ? point.y ?? null : null,
      customdata: point ? point.customdata ?? null : null,
      grid: Boolean(event && event._starplotGrid),
      emitted_at_ms: now(),
    };
  };
  const attach = () => {
    const gd = chart();
    if (!gd || typeof gd.on !== "function" || state.attached) return;
    gd.on("plotly_hover", capture("hover"));
    gd.on("plotly_click", capture("click"));
    state.attached = true;
  };
  state.arm = (kind) => {
    attach();
    const grid = snapshot();
    state.armed = {
      kind,
      armed_at_ms: now(),
      index_built_at_arm: grid.indexBuilt,
      warmed_at_arm_ms: grid.warmedAt,
      target_layers_at_arm: grid.layers,
    };
    state.input = null;
    state.event = null;
    return state.armed;
  };
  state.read = () => {
    const grid = snapshot();
    return {
      armed: state.armed,
      input: state.input,
      event: state.event,
      warmed_at_ms: grid.warmedAt,
      target_layers_after_warm: grid.layers,
      render_at_ms: finite(document.body && document.body.dataset.starplotRenderMs),
    };
  };
  const ready = () => {
    attach();
    const config = window.__starplotEarlyConfig;
    if (!config || state.armed || !state.attached
        || !document.body || document.body.dataset.starplotRendered !== "true") return;
    const armed = state.arm(config.kind);
    const gd = chart(), r = gd.getBoundingClientRect();
    const axes = gd._fullLayout;
    let client = config.aim && config.aim.client;
    if (!client && axes && config.aim && config.aim.candidates) {
      const x = axes.xaxis, y = axes.yaxis;
      for (const candidate of config.aim.candidates) {
        const px = x.l2p(candidate[0]), py = y.l2p(candidate[1]);
        const cx = Math.round(r.left + x._offset + px);
        const cy = Math.round(r.top + y._offset + py);
        if ([px, py, cx, cy].every(Number.isFinite)
            && px > 20 && px < x._length - 20 && py > 20 && py < y._length - 20
            && cx > 20 && cx < innerWidth - 20 && cy > 20 && cy < innerHeight - 20) {
          client = [cx, cy];
          break;
        }
      }
    }
    window.__starplotEarlyReady(JSON.stringify({armed, client}));
  };
  new MutationObserver(ready).observe(document, {
    childList: true, subtree: true, attributes: true,
    attributeFilter: ["data-starplot-rendered"],
  });
  document.addEventListener("DOMContentLoaded", ready, { once: true });
  ready();
})();
"""


def prepare_early_page(page: Any) -> None:
    """Install capture before a fresh navigation without changing product code."""
    page.add_init_script(EARLY_INPUT_INIT_SCRIPT)


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def evaluate_early_input(timing: dict[str, object]) -> dict[str, object]:
    """Validate one pre-warm gesture timeline without permissive fallbacks."""
    for key in (
        "dispatch_at_ms",
        "handler_started_at_ms",
        "emitted_at_ms",
        "warmed_at_ms",
    ):
        if _number(timing.get(key)) is None:
            return {"status": "failed", "reason": f"missing {key}"}
    if timing.get("input_trusted") is not True:
        return {"status": "failed", "reason": "input was not trusted"}
    if timing.get("index_built_at_arm") is not False:
        return {
            "status": "failed",
            "reason": "index was already built before dispatch",
        }
    if timing.get("index_built_at_handler") is not False:
        return {
            "status": "failed",
            "reason": "index was built before the page handler",
        }

    dispatch = float(timing["dispatch_at_ms"])
    handler = float(timing["handler_started_at_ms"])
    emitted = float(timing["emitted_at_ms"])
    warmed = float(timing["warmed_at_ms"])
    if emitted < dispatch:
        return {"status": "failed", "reason": "emission precedes dispatch"}
    if handler < dispatch:
        return {"status": "failed", "reason": "handler precedes dispatch"}
    if emitted < handler:
        return {"status": "failed", "reason": "emission precedes the page handler"}
    if dispatch >= warmed:
        return {"status": "failed", "reason": "dispatch was not before warm"}
    if handler >= warmed:
        return {"status": "failed", "reason": "handler was not before warm"}
    return {
        "status": "measured",
        "reason": None,
        "queue_ms": handler - dispatch,
        "page_elapsed_ms": emitted - dispatch,
    }


def evaluate_ready_before_handler(timing: dict[str, object]) -> dict[str, object] | None:
    """Recognize a proven fast-ready timeline without passing the early gate.

    The measured click dispatch is the trusted mouseup timestamp, not the
    beginning of the entire mouse gesture.
    """
    keys = (
        "render_at_ms", "armed_at_ms", "dispatch_at_ms", "handler_started_at_ms",
        "emitted_at_ms", "warmed_at_ms", "warmed_at_handler_ms",
    )
    values = [_number(timing.get(key)) for key in keys]
    if any(value is None for value in values):
        return None
    if (
        timing.get("input_trusted") is not True
        or timing.get("index_built_at_arm") is not False
        or timing.get("index_built_at_handler") is not True
    ):
        return None
    render, armed, dispatch, handler, emitted, warmed, handler_warmed = values
    if not (0 <= render <= armed <= warmed <= handler <= emitted
            and armed <= dispatch <= handler and warmed == handler_warmed):
        return None
    return {
        "classification": "ready-before-dispatch" if warmed <= dispatch else "ready-before-handler",
        "ready_after_render_ms": warmed - render,
        "queue_ms": handler - dispatch,
        "page_elapsed_ms": emitted - dispatch,
    }


def _failure(
    reason: str, *, timing: dict[str, object] | None = None
) -> dict[str, object]:
    return {
        "ms": None,
        "event": None,
        "timing": timing or {},
        "status": "failed",
        "reason": reason,
        "identity": None,
    }


def evaluate_target_layer_input(timing: dict[str, object], layer_id: str) -> dict[str, object]:
    """Classify the independently identified layer at trusted handler entry.

    This supplements, never overwrites, the historical strict verdict.
    Mixed/missing entries are ambiguous and are not accepted.
    """
    keys = ("render_at_ms", "armed_at_ms", "dispatch_at_ms", "handler_started_at_ms",
            "emitted_at_ms", "warmed_at_ms", "driver_elapsed_ms")
    values = [_number(timing.get(key)) for key in keys]
    if timing.get("input_trusted") is not True or any(v is None for v in values):
        return {"status": "failed", "reason": "missing trusted input timeline"}
    render, arm, dispatch, handler, emitted, warm, elapsed = values
    if not (0 <= render <= arm <= dispatch <= handler <= emitted and arm <= warm
            and elapsed >= emitted - dispatch >= 0):
        return {"status": "failed", "reason": "inconsistent input timeline"}
    snapshots = []
    for key in ("target_layers_at_arm", "target_layers_at_handler", "target_layers_after_warm"):
        layers = timing.get(key)
        pair = layers.get(layer_id) if isinstance(layers, dict) else None
        if not isinstance(pair, list) or len(pair) != 2 or any(type(v) is not int for v in pair):
            return {"status": "failed", "reason": "missing target-layer observation"}
        snapshots.append(pair)
    (arm_count, arm_ready), (count, ready), (final_count, final_ready) = snapshots
    if not (arm_count == count == final_count == final_ready > 0
            and 0 <= arm_ready <= ready <= count and ready in (0, count)
            and (ready == count or handler < warm)):
        return {"status": "failed", "reason": "ambiguous target-layer readiness"}
    return {
        "status": "measured",
        "layer_id": layer_id,
        "classification": "ready-at-handler" if ready == count else "pending-at-handler",
        "queue_ms": handler - dispatch,
        "page_elapsed_ms": emitted - dispatch,
        "driver_elapsed_ms": elapsed,
    }


def _client_coordinates(aim: object) -> tuple[float, float] | None:
    if not isinstance(aim, dict):
        return None
    client = aim.get("client")
    if not isinstance(client, (list, tuple)) or len(client) != 2:
        return None
    x, y = _number(client[0]), _number(client[1])
    if x is None or y is None:
        return None
    return x, y


def _dispatch_cdp_mouse(cdp: Any, kind: str, x: float, y: float) -> None:
    """Deliver one trusted Chromium gesture; never synthesize a DOM event."""
    timestamp = time.time()
    common = {"x": x, "y": y, "timestamp": timestamp}
    if kind == "hover":
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", **common})
        return
    if kind == "click":
        cdp.send(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "button": "left", "clickCount": 1, **common},
        )
        cdp.send(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseReleased",
                "button": "left",
                "clickCount": 1,
                "timestamp": time.time(),
                "x": x,
                "y": y,
            },
        )
        return
    raise ValueError(f"kind must be 'hover' or 'click', got {kind!r}")


def _timing_snapshot(raw: object) -> tuple[dict[str, object], dict[str, object] | None]:
    if not isinstance(raw, dict):
        return {}, None
    armed = raw.get("armed") if isinstance(raw.get("armed"), dict) else {}
    input_event = raw.get("input") if isinstance(raw.get("input"), dict) else {}
    emitted = raw.get("event") if isinstance(raw.get("event"), dict) else None
    timing = {
        "armed_at_ms": armed.get("armed_at_ms"),
        "dispatch_at_ms": input_event.get("dispatch_at_ms"),
        "handler_started_at_ms": input_event.get("handler_started_at_ms"),
        "emitted_at_ms": emitted.get("emitted_at_ms") if emitted else None,
        "warmed_at_ms": raw.get("warmed_at_ms"),
        "warmed_at_handler_ms": input_event.get("warmed_at_handler_ms"),
        "render_at_ms": raw.get("render_at_ms"),
        "index_built_at_arm": armed.get("index_built_at_arm"),
        "index_built_at_handler": input_event.get("index_built_at_handler"),
        "input_trusted": input_event.get("input_trusted"),
        "target_layers_at_arm": armed.get("target_layers_at_arm"),
        "target_layers_at_handler": input_event.get("target_layers_at_handler"),
        "target_layers_after_warm": raw.get("target_layers_after_warm"),
    }
    if emitted:
        emitted = {
            key: emitted.get(key)
            for key in (
                "layerId",
                "sourceRow",
                "pointIndex",
                "x",
                "y",
                "customdata",
                "grid",
            )
        }
    return timing, emitted


def _has_identity_fields(event: object) -> bool:
    return (
        isinstance(event, dict)
        and event.get("layerId") is not None
        and event.get("sourceRow") is not None
    )


def measure_early_input(
    page: Any,
    uri: str,
    kind: str,
    timeout_ms: int,
    aim_provider: Callable[[Any], dict[str, object] | None],
    identity_verifier: Callable[
        [Any, dict[str, object], dict[str, object], dict[str, object]], bool | None
    ],
    *,
    target_layer_readiness: bool = False,
) -> dict[str, object]:
    """Measure one CDP gesture on its own fresh navigation.

    ``aim_provider`` runs before navigation: it returns independent source
    ``candidates`` for live-axis projection, or explicit fixture ``client``
    coordinates. It must not inspect a previously loaded product page.

    ``ms`` uses the driver's monotonic clock immediately around CDP input and
    event observation, so main-thread queueing is included.  The nested
    ``timing`` fields use the page clock; ``dispatch_at_ms`` comes from the
    trusted DOM event's normalized timestamp, not a JavaScript dispatch.
    """
    if kind not in {"hover", "click"}:
        raise ValueError(f"kind must be 'hover' or 'click', got {kind!r}")
    if not isinstance(timeout_ms, int) or timeout_ms <= 0:
        raise ValueError("timeout_ms must be a positive integer")

    cdp = None
    script_id = None
    ready = {}
    started = None

    def receive_ready(notification):
        if notification.get("name") != "__starplotEarlyReady" or ready:
            return
        ready.update(json.loads(notification["payload"]))

    try:
        # All source sampling and transport setup precede navigation. The
        # rendered mutation notification must not wait behind an oracle scan.
        aim = aim_provider(page)
        cdp = page.context.new_cdp_session(page)
        cdp.send("Page.enable")
        cdp.send("Runtime.enable")
        cdp.send("Runtime.addBinding", {"name": "__starplotEarlyReady"})
        cdp.on("Runtime.bindingCalled", receive_ready)
        script_id = cdp.send("Page.addScriptToEvaluateOnNewDocument", {
            "source": "window.__starplotEarlyConfig = "
            + json.dumps({"kind": kind, "aim": aim, "targetLayerReadiness": target_layer_readiness})
            + ";\n" + EARLY_INPUT_INIT_SCRIPT,
        })["identifier"]
        page.goto(uri, wait_until="commit", timeout=timeout_ms)
        deadline = time.perf_counter() + timeout_ms / 1000
        while not ready:
            if time.perf_counter() >= deadline:
                raise TimeoutError("render-ready CDP notification timed out")
            # Pump connected transport only. No renderer evaluate round-trip,
            # source scan, or nested sync CDP call blocks notification delivery.
            page.wait_for_timeout(1)
        coordinates = _client_coordinates(ready)
        if coordinates is None:
            return _failure("aim provider returned no finite client coordinates")

        armed = ready.get("armed")
        if not isinstance(armed, dict):
            return _failure("early-input capture was not installed")
        if not target_layer_readiness and armed.get("index_built_at_arm") is not False:
            return _failure(
                "index was already built before dispatch",
                timing={
                    "index_built_at_arm": armed.get("index_built_at_arm"),
                    "warmed_at_ms": armed.get("warmed_at_arm_ms"),
                },
            )

        started = time.perf_counter()
        _dispatch_cdp_mouse(cdp, kind, *coordinates)
        page.wait_for_function(
            """kind => {
                const state = window.__starplotEarlyInput;
                return Boolean(state && state.input && state.event
                  && state.input.kind === kind);
            }""",
            arg=kind,
            timeout=timeout_ms,
        )
        # End the event round-trip at observation. A later idle index
        # warm remains mandatory timeline proof, not input latency.
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        page.wait_for_function(
            """() => {
                const gd = document.getElementById('starplot-chart');
                const pick = gd && gd._starplotGridPick;
                return Boolean(pick
                  && typeof pick.warmedAt === 'number'
                  && Number.isFinite(pick.warmedAt));
            }""",
            timeout=timeout_ms,
        )
        raw = page.evaluate("window.__starplotEarlyInput.read()")
    except Exception as error:  # noqa: BLE001 - a missing proof is a measured failure
        timing = {}
        try:
            raw = page.evaluate("window.__starplotEarlyInput && window.__starplotEarlyInput.read()")
            timing, _event = _timing_snapshot(raw)
        except Exception as capture_error:  # noqa: BLE001 - preserve partial proof when available
            logger.warning("Could not retain early-input timing: %s", capture_error)
        return _failure(
            f"early input evidence unavailable: {type(error).__name__}: {error}",
            timing=timing,
        )
    finally:
        if cdp is not None:
            try:
                if script_id is not None:
                    cdp.send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": script_id})
            except Exception as cleanup_error:  # noqa: BLE001 - closed transport must retain failure evidence
                logger.warning("Could not remove early-input capture script: %s", cleanup_error)
            try:
                cdp.detach()
            except Exception as cleanup_error:  # noqa: BLE001 - cleanup is not input evidence
                logger.warning("Could not detach early-input CDP session: %s", cleanup_error)

    timing, event = _timing_snapshot(raw)
    verdict = evaluate_early_input(timing)
    timing.update(
        {
            "queue_ms": verdict.get("queue_ms"),
            "page_elapsed_ms": verdict.get("page_elapsed_ms"),
            "driver_elapsed_ms": elapsed_ms,
        }
    )
    target_evidence = None
    if target_layer_readiness and _has_identity_fields(event):
        try:
            exact = identity_verifier(page, aim, event, {"client": list(coordinates)})
        except Exception:  # noqa: BLE001 - never accept an unverifiable event
            exact = None
        target_evidence = {
            **evaluate_target_layer_input(timing, event["layerId"]),
            "event": event,
            "identity": exact if exact is True or exact is False else None,
        }
    if verdict["status"] != "measured":
        failure = _failure(str(verdict["reason"]), timing=timing)
        if target_evidence is not None:
            failure["target_layer_evidence"] = target_evidence
        ready = evaluate_ready_before_handler(timing)
        if ready is not None and _has_identity_fields(event):
            try:
                identity = target_evidence["identity"] if target_evidence else identity_verifier(page, aim, event, {"client": list(coordinates)})
            except Exception:  # noqa: BLE001 - unverified diagnostic is not a pass
                identity = None
            failure["ready_before_handler_evidence"] = {
                **ready,
                "event": event,
                "driver_elapsed_ms": elapsed_ms,
                "identity": identity if identity is True or identity is False else None,
            }
        return failure
    if not _has_identity_fields(event):
        return _failure("emitted event is missing layerId or sourceRow", timing=timing)

    try:
        identity = target_evidence["identity"] if target_evidence else identity_verifier(page, aim, event, {"client": list(coordinates)})
    except Exception:  # noqa: BLE001 - an oracle exception is unmeasured, never pass
        identity = None
    return {
        "ms": elapsed_ms,
        "event": event,
        "timing": timing,
        "status": "measured",
        "reason": None,
        "identity": identity if identity is True or identity is False else None,
        **({"target_layer_evidence": target_evidence} if target_evidence is not None else {}),
    }
