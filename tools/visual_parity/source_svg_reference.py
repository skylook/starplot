"""Original native example evidence, without compiling an interactive scene.

Execution is restricted to an inventoried original script in a disposable Python
process. The script, its export calls, filenames, and raster postprocessing are
not rewritten. These snapshots are capture evidence, not transformed renderers.
"""

import ast
import copy
import difflib
import hashlib
import inspect
import json
import os
import random
import runpy
import subprocess
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from types import MappingProxyType


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class ExampleCase:
    original: str
    interactive: str
    original_sha256: str
    interactive_sha256: str
    source_diff: str
    outputs: tuple


@dataclass(frozen=True)
class Exclusion:
    path: str
    reason: str


@dataclass(frozen=True)
class ExampleInventory:
    cases: tuple[ExampleCase, ...]
    exclusions: tuple[Exclusion, ...]


@dataclass(frozen=True)
class SourceNode:
    route: tuple[int, ...]
    preorder: int
    kind: str
    source_id: str | None
    properties: object
    attrs: object
    effective_clips: tuple
    metadata: object
    metadata_ordinal: int | None
    row_ordinal: int | None
    in_defs: bool
    source_call: object


@dataclass(frozen=True)
class SourceCapture:
    ordinal: int
    receiver_ordinal: int
    receiver_names: tuple[str, ...]
    runtime_filename: str
    seed: int
    source: ExampleCase
    svg_bytes: bytes
    svg_sha256: str
    svg_path: str
    width: float
    height: float
    placements: object
    nodes: tuple[SourceNode, ...]
    text_as_path: bool


def _dump(node):
    return ast.dump(node, include_attributes=False)


class _HtmlSuffix(ast.NodeTransformer):
    def visit_Constant(self, node):
        if isinstance(node.value, str):
            for suffix in (".png", ".jpg", ".svg"):
                if node.value.endswith(suffix):
                    node.value = node.value[: -len(suffix)] + ".html"
                    break
        return node


def _source_contract(native, interactive, *, overlay=False):
    """Narrow reviewed AST contract; every non-export drawing call stays exact."""
    trees = [ast.parse(native), ast.parse(interactive)]
    if overlay:
        # The twin lives in examples/interactive. Identical expressions would
        # select two different files. Normalize only this exact path pair.
        for tree, parent in zip(trees, ("parent", "parent.parent"), strict=True):
            expected = ast.parse(
                f'IMAGE = Path(__file__).{parent} / "andromeda.jpeg"'
            ).body[0]
            matches = [node for node in tree.body if _dump(node) == _dump(expected)]
            if len(matches) != 1:
                raise ValueError("overlay asset must be examples/andromeda.jpeg")
            matches[0].value = ast.Constant(value="examples/andromeda.jpeg")
    families = {"MapPlot", "ZenithPlot", "HorizonPlot", "OpticPlot", "GalaxyPlot"}
    imports = [
        n
        for n in trees[1].body
        if isinstance(n, ast.ImportFrom) and n.module == "starplot.interactive"
    ]
    if len(imports) != 1 or len(imports[0].names) != 1:
        raise ValueError("expected one documented interactive class import")
    imported = imports[0].names[0]
    family = imported.name.removeprefix("Interactive")
    if imported.name != "Interactive" + family or family not in families or imported.asname is not None:
        raise ValueError("unsupported interactive class substitution")
    exports = [[], []]
    for index, tree in enumerate(trees):
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        body = []
        for position, node in enumerate(tree.body):
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                continue
            if isinstance(node, ast.ImportFrom):
                if index and node.module == "starplot.interactive":
                    continue
                if node.module in ("starplot", "starplot.styles"):
                    node.names = [
                        n
                        for n in node.names
                        if n.name != family and (n.asname or n.name) in used
                    ]
                    if not node.names:
                        continue
            call = node.value if isinstance(node, ast.Expr) else None
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
                if call.func.attr == "export" and not index:
                    exports[0].append(copy.deepcopy(call))
                elif call.func.attr == "export_html":
                    if not index:
                        raise ValueError("original has interactive output")
                    previous = tree.body[position - 1] if position else None
                    boundary = (
                        previous.value if isinstance(previous, ast.Expr) else None
                    )
                    if not (
                        isinstance(boundary, ast.Call)
                        and isinstance(boundary.func, ast.Attribute)
                        and boundary.func.attr == "export"
                        and _dump(boundary.func.value) == _dump(call.func.value)
                    ):
                        raise ValueError(
                            "HTML export must immediately follow its corresponding native export"
                        )
                    exports[1].append(copy.deepcopy(call))
                    continue
            if index:
                for item in ast.walk(node):
                    if isinstance(item, ast.Name) and item.id == "Interactive" + family:
                        item.id = family
                    if (
                        isinstance(item, ast.Call)
                        and isinstance(item.func, ast.Attribute)
                        and item.func.attr in ("create_optic", "create_map")
                    ):
                        extra = [kw for kw in item.keywords if kw.arg == "plot_class"]
                        expected = "OpticPlot" if item.func.attr == "create_optic" else "MapPlot"
                        if (
                            len(extra) != 1
                            or family != expected
                            or not isinstance(extra[0].value, ast.Name)
                            or extra[0].value.id != imported.name
                        ):
                            raise ValueError(f"unsupported {item.func.attr} factory substitution")
                        item.keywords.remove(extra[0])
            body.append(node)
        tree.body = body
    if _dump(trees[0]) != _dump(trees[1]):
        raise ValueError("drawing/data/style/body mismatch")
    if not exports[0] or len(exports[0]) != len(exports[1]):
        raise ValueError("missing or duplicate paired outputs")
    outputs = []
    for old, new in zip(*exports, strict=True):
        if _dump(old.func.value) != _dump(new.func.value):
            raise ValueError("export receiver changed")
        if len(old.args) != 1 or len(new.args) != 1:
            raise ValueError("unsupported output filename arguments")
        if _dump(_HtmlSuffix().visit(copy.deepcopy(old.args[0]))) != _dump(new.args[0]):
            raise ValueError("HTML output filename changed beyond suffix")
        if {kw.arg: ast.literal_eval(kw.value) for kw in new.keywords} != {
            "data_mode": "inline",
            "library_mode": "inline",
        }:
            raise ValueError("HTML output delivery changed")
        outputs.append((_dump(old.func.value), _dump(old.args[0])))
    return tuple(outputs)


def discover_examples(root: Path) -> ExampleInventory:
    """Recursively enumerate pairs and explicitly identify the auxiliary runner."""
    root = Path(root).resolve()
    base = root / "examples"
    cases, excluded, paired = [], [], set()
    for original in sorted(base.rglob("*.py")):
        relative = original.relative_to(base)
        if relative.parts[0] == "interactive":
            continue
        if relative == Path("examples.py"):
            excluded.append(
                Exclusion(
                    "examples/examples.py",
                    "auxiliary example runner; not a drawing pair",
                )
            )
            continue
        interactive = (
            base / "interactive" / relative.parent / (original.stem + "_interactive.py")
        )
        if not interactive.is_file():
            raise ValueError(f"missing interactive pair: {original.relative_to(root)}")
        a, b = original.read_text(), interactive.read_text()
        overlay = relative == Path("optic_image_overlay.py")
        if overlay and not (base / "andromeda.jpeg").is_file():
            raise ValueError("missing overlay asset: examples/andromeda.jpeg")
        outputs = _source_contract(a, b, overlay=overlay)
        cases.append(
            ExampleCase(
                str(original.relative_to(root)),
                str(interactive.relative_to(root)),
                _sha(original.read_bytes()),
                _sha(interactive.read_bytes()),
                "".join(
                    difflib.unified_diff(
                        a.splitlines(True),
                        b.splitlines(True),
                        fromfile=str(original.relative_to(root)),
                        tofile=str(interactive.relative_to(root)),
                    )
                ),
                outputs,
            )
        )
        paired.add(interactive)
    unmatched = set((base / "interactive").rglob("*.py")) - paired
    if unmatched:
        raise ValueError(
            f"unmatched interactive sources: {sorted(map(str, unmatched))}"
        )
    return ExampleInventory(tuple(cases), tuple(excluded))


def _capture_case(script: Path):
    script = Path(script).resolve()
    root = next((p.parent for p in script.parents if p.name == "examples"), None)
    if root is None:
        raise ValueError("script must be inside a repository examples directory")
    case = next(
        (c for c in discover_examples(root).cases if root / c.original == script), None
    )
    if case is None:
        raise ValueError("script is not an inventoried original")
    return root, case


def load_native_captures(
    script: Path, evidence: Path, seed: int = 0
) -> tuple[SourceCapture, ...]:
    """Reopen authenticated prior snapshots without running the drawing script."""
    root, case = _capture_case(script)
    return _read_native_captures(root, case, Path(evidence).resolve(strict=True), seed)


def capture_native_exports(
    script: Path, evidence: Path, seed: int = 0, *, record_inputs: bool = False
) -> tuple[SourceCapture, ...]:
    """Run only the unchanged inventoried source; preserve its ordinary outputs.

    A new evidence directory prevents stale artifacts from impersonating outputs.
    The child always restores class slots, including on source exceptions.
    ``record_inputs=True`` wraps the child in the H2 reader-input observer and
    requires a completed ``source-input-data.json`` sidecar.
    """
    script, evidence = Path(script).resolve(), Path(evidence).resolve()
    root, case = _capture_case(script)
    evidence.mkdir(parents=True, exist_ok=False)
    project = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        (str(project), str(project / "src"), env.get("PYTHONPATH", ""))
    )
    if record_inputs:
        bootstrap = (
            "import sys\n"
            "sys.modules['readline']=None\n"
            "from tools.visual_parity.input_data_provenance import record_input_data\n"
            "with record_input_data('source-input-data.json', role='source', "
            "script=sys.argv[1], seed=int(sys.argv[2])):\n"
            "    from tools.visual_parity.source_svg_reference import _run\n"
            "    _run()\n"
        )
    else:
        bootstrap = "import sys; sys.modules['readline']=None; from tools.visual_parity.source_svg_reference import _run; _run()"
    process = subprocess.run(
        [sys.executable, "-c", bootstrap, str(script), str(seed)],
        cwd=evidence,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    (evidence / "capture.log").write_text(process.stdout + process.stderr)
    if process.returncode:
        raise RuntimeError(f"original capture failed: {process.stdout}{process.stderr}")
    if record_inputs:
        manifest_path = evidence / "source-input-data.json"
        if not manifest_path.is_file():
            raise ValueError("record_inputs source manifest missing")
        if not json.loads(manifest_path.read_text()).get("completed"):
            raise ValueError("source input-provenance manifest incomplete")
    with (evidence / "source-capture.json").open("rb") as snapshot:
        snapshot_sha256 = hashlib.file_digest(snapshot, "sha256").hexdigest()
    provenance = {
        "source": asdict(case),
        "seed": seed,
        "snapshot_sha256": snapshot_sha256,
    }
    (evidence / "source-provenance.json").write_text(json.dumps(provenance, indent=2))
    return _read_native_captures(root, case, evidence, seed)


def _read_native_captures(root, case, evidence, seed):
    provenance = json.loads((evidence / "source-provenance.json").read_text())
    snapshot = (evidence / "source-capture.json").read_bytes()
    if (
        provenance.get("snapshot_sha256") != _sha(snapshot)
        or provenance.get("source") != json.loads(json.dumps(asdict(case)))
        or provenance.get("seed") != seed
    ):
        raise ValueError("source snapshot/provenance mismatch")
    rows = json.loads(snapshot)
    del snapshot
    if len(rows) != len(case.outputs):
        raise ValueError("runtime export count differs from paired source outputs")
    captures = []
    for index, row in enumerate(rows):
        svg = (evidence / row.pop("svg_path")).resolve()
        if row["ordinal"] != index or not svg.is_relative_to(evidence):
            raise ValueError("source snapshot export identity/containment mismatch")
        payload = svg.read_bytes()
        if _sha(payload) != row["svg_sha256"]:
            raise ValueError("captured SVG hash mismatch")
        nodes = tuple(
            SourceNode(
                **{
                    **n,
                    "route": tuple(n["route"]),
                    "properties": _freeze(n["properties"]),
                    "attrs": _freeze(n["attrs"]),
                    "metadata": _freeze(n["metadata"]),
                    "source_call": _freeze(n["source_call"]),
                    "effective_clips": _freeze(n["effective_clips"]),
                }
            )
            for n in row.pop("nodes")
        )
        row["receiver_names"] = tuple(row["receiver_names"])
        row["placements"] = _freeze(row["placements"])
        captures.append(
            SourceCapture(
                **row,
                seed=seed,
                source=case,
                svg_path=str(svg),
                svg_bytes=payload,
                nodes=nodes,
            )
        )
    if (
        _sha((root / case.original).read_bytes()) != case.original_sha256
        or _sha((root / case.interactive).read_bytes()) != case.interactive_sha256
    ):
        raise ValueError("source inputs mutated during capture")
    return tuple(captures)


def _run():
    """Private fixed subprocess entry point, not a general command runner."""
    import numpy as np

    from starplot.svg import symbols
    from starplot.svg.canvas import Canvas
    from starplot.svg.layout import Layout

    script, seed = Path(sys.argv[1]), int(sys.argv[2])
    random.seed(seed)
    np.random.seed(seed)
    originals = {
        (cls, name): cls.__dict__[name]
        for cls, name in (
            (Canvas, "record_object_metadata"),
            (Canvas, "marker"),
            (Canvas, "_emit_marker_batch"),
            (Canvas, "_add_element"),
            (Canvas, "export"),
            (Canvas, "render"),
            (Layout, "compose"),
            (symbols, "create"),
        )
    }
    bindings, active, compositions, exports, receivers, filenames = (
        [],
        [],
        [],
        [],
        [],
        set(),
    )
    rendered = []
    calls = []
    metadata_rows_seen = 0
    create_signature = inspect.signature(originals[symbols, "create"])

    def add(canvas, zorder, element):
        result = originals[Canvas, "_add_element"](canvas, zorder, element)
        if active and active[-1]["canvas"] is canvas:
            active[-1]["emitted"].append(element)
        return result

    def create(*args, **kwargs):
        if not active:
            return originals[symbols, "create"](*args, **kwargs)
        arguments = create_signature.bind(*args, **kwargs).arguments
        origin = copy.deepcopy(
            {
                "anchor": (arguments["x"], arguments["y"]),
                "size": arguments["size"],
                "symbol": arguments["symbol"],
            }
        )
        element = originals[symbols, "create"](*args, **kwargs)
        active[-1]["glyphs"].append((element, origin))
        return element

    def spy(name, batch):
        original = originals[Canvas, name]
        signature = inspect.signature(original)

        def wrapped(canvas, *args, **kwargs):
            nonlocal metadata_rows_seen
            arguments = signature.bind(canvas, *args, **kwargs)
            metadata = arguments.arguments.get("metadata")
            ordinal = len(calls)
            calls.append(name)
            # Batch inputs are already displayed coordinates. Snapshot the actual
            # bound columns, never reproject or infer an anchor from SVG geometry.
            columns = (
                copy.deepcopy(
                    (
                        arguments.arguments["xs"],
                        arguments.arguments["ys"],
                        arguments.arguments["sizes"],
                        arguments.arguments["style"].symbol,
                    )
                )
                if batch
                else None
            )
            emitted = []
            glyphs = []
            active.append({"canvas": canvas, "emitted": emitted, "glyphs": glyphs})
            try:
                result = original(canvas, *args, **kwargs)
            finally:
                active.pop()
            if len(emitted) != 1:
                raise ValueError(f"ambiguous {name} emitted elements")
            elements = list(emitted[0].children) if batch else emitted
            if len(elements) != len(glyphs) or any(
                element is not created[0]
                for element, created in zip(elements, glyphs, strict=True)
            ):
                raise ValueError(f"ambiguous {name} actual source glyph association")
            metadata_state = (
                "none"
                if metadata is None
                else "empty"
                if len(metadata) == 0
                else "present"
            )
            if batch:
                rows = (
                    list(metadata)
                    if metadata_state == "present"
                    else [None] * len(elements)
                )
            else:
                rows = [metadata]
            if len(rows) != len(elements):
                raise ValueError("source metadata row count differs from actual glyphs")
            # Keep business-row ordinals independent of newly retained glyph-only
            # calls, including a provided empty scalar mapping or null batch row.
            metadata_ordinal = None
            if metadata is not None and (not batch or metadata_state == "present"):
                metadata_ordinal = metadata_rows_seen
                metadata_rows_seen += len(rows)
            for row, (element, meta, (_, origin)) in enumerate(
                zip(elements, rows, glyphs, strict=True)
            ):
                if batch:
                    expected = {
                        "anchor": (columns[0][row], columns[1][row]),
                        "size": columns[2][row],
                        "symbol": columns[3],
                    }
                    if origin != expected:
                        raise ValueError(
                            "actual source glyph differs from bound displayed batch inputs"
                        )
                    origin = expected
                origin.update(
                    method=name, ordinal=ordinal, metadata_state=metadata_state
                )
                bindings.append(
                    (
                        canvas,
                        element,
                        copy.deepcopy(meta),
                        metadata_ordinal,
                        row if batch else None,
                        origin,
                    )
                )
            return result

        return wrapped

    def compose(layout, *args, **kwargs):
        composition = originals[Layout, "compose"](layout, *args, **kwargs)
        compositions.append(composition)
        return composition

    def render(canvas, *args, **kwargs):
        value = originals[Canvas, "render"](canvas, *args, **kwargs)
        rendered.append(value)
        return value

    def export(canvas, filename, text_as_path=False, scale=1):
        path = Path(filename)
        absolute = path.resolve()
        if not absolute.is_relative_to(Path.cwd()) or absolute in filenames:
            raise ValueError(f"outside or duplicate output: {filename}")
        filenames.add(absolute)
        names = set()
        frame = inspect.currentframe().f_back
        receiver = canvas
        while frame:
            if (
                frame.f_code.co_filename == str(script)
                and frame.f_code.co_name == "<module>"
            ):
                for name, value in frame.f_locals.items():
                    if value is canvas or getattr(value, "canvas", None) is canvas:
                        names.add(name)
                        receiver = value
                break
            frame = frame.f_back
        del frame
        if not names:
            raise ValueError(f"unresolved source export receiver: {filename}")
        if not any(r is receiver for r in receivers):
            receivers.append(receiver)
        start = len(compositions)
        render_start = len(rendered)
        result = originals[Canvas, "export"](
            canvas, filename, text_as_path=text_as_path, scale=scale
        )
        if len(compositions) != start + 1:
            raise ValueError(
                f"expected one finalized Composition for export: {filename}"
            )
        composition = compositions[-1]
        mode = True if str(filename).endswith("png") else text_as_path
        svg = composition.svg.render(text_as_path=mode).encode()
        if len(rendered) != render_start + 1 or rendered[-1].encode() != svg:
            raise ValueError(
                "finalized Composition differs from actual native render input"
            )
        ordinal = len(exports)
        artifact = Path(f"source-{ordinal:04d}.svg")
        if not str(filename).endswith("png") and absolute.read_bytes() != svg:
            raise ValueError(
                "captured finalized source render differs from real exported bytes"
            )
        artifact.write_bytes(svg)
        nodes, references = [], {}

        def walk(element, route=(), clips=(), in_defs=False):
            in_defs = in_defs or element.name == "defs"
            clip = element.attrs.get("clip-path")
            if clip is not None:
                clips = (*clips, (route, copy.deepcopy(clip)))
            properties = {
                f.name: copy.deepcopy(getattr(element, f.name))
                for f in fields(element)
                if f.name not in ("id", "children", "attrs", "metadata")
            }
            node = dict(
                route=route,
                preorder=len(nodes),
                kind=element.name,
                source_id=element.id,
                properties=properties,
                attrs=copy.deepcopy(element.attrs),
                effective_clips=clips,
                metadata=copy.deepcopy(getattr(element, "metadata", None)),
                metadata_ordinal=None,
                row_ordinal=None,
                in_defs=in_defs,
                source_call=None,
            )
            nodes.append(node)
            if not in_defs:
                references.setdefault(id(element), []).append(node)
            for index, child in enumerate(element.children):
                walk(child, (*route, index), clips, in_defs)

        walk(composition.svg)
        for owner, element, metadata, metadata_ordinal, row, source_call in bindings:
            if owner is not canvas:
                continue
            matches = references.get(id(element), [])
            if not matches:
                raise ValueError(
                    f"dropped source metadata/glyph element before export: {filename}"
                )
            if len(matches) != 1:
                raise ValueError(
                    f"ambiguous shared metadata source routes: {[n['route'] for n in matches]}"
                )
            matches[0].update(
                metadata=metadata,
                metadata_ordinal=metadata_ordinal,
                row_ordinal=row,
                source_call=source_call,
            )
        exports.append(
            dict(
                ordinal=ordinal,
                receiver_ordinal=next(
                    i for i, r in enumerate(receivers) if r is receiver
                ),
                receiver_names=sorted(names),
                runtime_filename=str(filename),
                svg_path=str(artifact),
                svg_sha256=_sha(svg),
                width=composition.width,
                height=composition.height,
                placements={
                    name: asdict(value)
                    for name, value in composition.placements.items()
                },
                nodes=nodes,
                text_as_path=mode,
            )
        )
        return result

    try:
        # Observe the same source objects without allocating metadata for
        # ordinary static exports outside this isolated capture process.
        Canvas.record_object_metadata = True
        Canvas._add_element = add
        Canvas.marker = spy("marker", False)
        Canvas._emit_marker_batch = spy("_emit_marker_batch", True)
        symbols.create = create
        Canvas.export = export
        Canvas.render = render
        Layout.compose = compose
        sys.argv = [str(script)]
        sys.path.insert(0, str(script.parent))
        runpy.run_path(str(script), run_name="__main__")

        def scalar(value):
            if isinstance(value, np.generic):
                return value.item()
            if isinstance(value, np.ndarray):
                return value.tolist()
            raise TypeError(f"unsupported source value: {type(value).__name__}")

        Path("source-capture.json").write_text(
            json.dumps(exports, allow_nan=False, default=scalar)
        )
    finally:
        for (cls, name), original in originals.items():
            setattr(cls, name, original)
