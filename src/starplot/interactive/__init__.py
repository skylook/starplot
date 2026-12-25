"""Backend-neutral Scene foundation and optional Plotly rendering."""

from starplot.interactive.arrow_transport import (
    decode_layer_stream,
    encode_layer_stream,
    encode_table_stream,
    layer_content_hash,
    layer_to_table,
)
from starplot.interactive.commands import DrawingCommand
from starplot.interactive.recorder import DrawingRecorder
from starplot.interactive.scene import (
    ColumnarData,
    FullResolutionPolicy,
    InteractionPolicy,
    LodPolicy,
    MagnitudeLodPolicy,
    SceneCapabilities,
    SceneKind,
    SceneLayer,
    ScenePackage,
    ViewportRequest,
    readonly_array,
)
from starplot.interactive.scene_manifest import (
    CapabilitiesModel,
    DataSourceModel,
    LayerManifestModel,
    SceneManifestModel,
    build_scene_manifest,
    canonical_manifest_bytes,
    parse_scene_manifest,
    scene_content_hash,
)
from starplot.interactive.scene_provider import (
    CatalogDetailProvider,
    LayerRequest,
    SceneProvider,
    SceneResponse,
)
from starplot.interactive.scene_validation import LoaderLimits
from starplot.interactive.web_export import (
    DataMode,
    ExportResult,
    LibraryMode,
    export_scene_html,
)

__all__ = [
    "CapabilitiesModel",
    "CatalogDetailProvider",
    "ColumnarData",
    "DataMode",
    "DataSourceModel",
    "DrawingCommand",
    "DrawingRecorder",
    "ExportResult",
    "FullResolutionPolicy",
    "InteractionPolicy",
    "InteractiveGalaxyPlot",
    "InteractiveHorizonPlot",
    "InteractiveMapPlot",
    "InteractiveOpticPlot",
    "InteractiveZenithPlot",
    "LayerManifestModel",
    "LayerRequest",
    "LibraryMode",
    "LoaderLimits",
    "LodPolicy",
    "MagnitudeLodPolicy",
    "PlotlyRenderer",
    "PlotlySceneAdapter",
    "SceneCapabilities",
    "SceneKind",
    "SceneLayer",
    "SceneManifestModel",
    "ScenePackage",
    "SceneProvider",
    "SceneResponse",
    "ViewportRequest",
    "build_scene_manifest",
    "canonical_manifest_bytes",
    "decode_layer_stream",
    "encode_layer_stream",
    "encode_table_stream",
    "export_scene_html",
    "layer_content_hash",
    "layer_to_table",
    "parse_scene_manifest",
    "readonly_array",
    "scene_content_hash",
]


def __getattr__(name):
    from importlib import import_module

    optional_renderers = {
        "PlotlyRenderer": "starplot.interactive.plotly_renderer",
        "PlotlySceneAdapter": "starplot.interactive.plotly_adapter",
    }
    if name in optional_renderers:
        return getattr(import_module(optional_renderers[name]), name)
    if name in {
        "InteractiveMapPlot", "InteractiveZenithPlot", "InteractiveHorizonPlot",
        "InteractiveOpticPlot", "InteractiveGalaxyPlot",
    }:
        return getattr(import_module("starplot.interactive.plots"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
