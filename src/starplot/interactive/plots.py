"""Interactive plot classes — drop-in replacements for starplot plots that
additionally support interactive Plotly HTML export.

The interactive classes record the same finalized native geometry as the
regular SVG/PNG output; ``export`` keeps producing identical static files.
``export_html`` renders that scene as an interactive HTML page, and
``to_plotly`` renders the bounded Plotly Figure subset.

Usage::

    from starplot.interactive import InteractiveMapPlot
    from starplot import Miller, _

    p = InteractiveMapPlot(projection=Miller(), ra_min=60, ra_max=120)
    p.stars(where=[_.magnitude < 8])
    p.constellations()
    p.export("chart.png")           # native SVG/PNG export (unchanged)
    p.export_html("chart.html")     # interactive Plotly HTML
    fig = p.to_plotly()             # plotly.graph_objects.Figure
"""

from __future__ import annotations

from pathlib import Path

from starplot.interactive.canvas import RecordingCanvas
from starplot.interactive.web_export import (
    DataMode,
    ExportResult,
    LibraryMode,
    export_scene_html,
)
from starplot.plots import GalaxyPlot, HorizonPlot, MapPlot, OpticPlot, ZenithPlot


class _InteractiveMixin:
    """Shared export surface for all Interactive*Plot classes."""

    _canvas_class = RecordingCanvas

    def compile_scene(self):
        """Compile the recorded native display-list into a Scene.

        The scene carries the finalized native geometry plus per-object
        identity metadata for the layers that recorded it (stars, DSOs,
        planets, sun, moon).
        """
        return self.canvas.compile_scene()

    def export_html(
        self,
        filename: str | Path,
        *,
        data_mode: DataMode | str = DataMode.EXTERNAL,
        library_mode: LibraryMode | str | None = None,
        data_url: str | None = None,
        allowed_data_origins: tuple[str, ...] = (),
        pack_small_layers: bool | None = None,
    ) -> ExportResult:
        """Export as an interactive Plotly HTML file.

        Args:
            filename: Output HTML file path. Relative paths are resolved
                against the current working directory and must stay inside
                it (directory traversal via ``..`` is rejected). Absolute
                paths are accepted.
            data_mode: ``"external"`` (default), ``"inline"``, or ``"remote"``.
            library_mode: ``"cdn"``, ``"directory"``, or ``"inline"``. CDN
                exports need network access when opened; ``directory`` and
                ``inline`` use locally bundled libraries and work offline.
            data_url: Required manifest URL for ``"remote"`` mode.
            allowed_data_origins: Explicit remote layer-origin allow-list.
            pack_small_layers: Combine small Arrow streams for static external
                HTML delivery. None automatically packs high request-count
                external/directory exports; False always keeps loose files
                for standalone manifest consumers.

        Returns:
            The written HTML path, optional bundle path, canonical manifest
            and layer bytes, and Scene hash.

        Raises:
            ValueError: If modes conflict, remote configuration is incomplete,
                or an output/remote URL is unsafe.
            NotImplementedError: If the scene uses a native feature the
                interactive renderer refuses to approximate.
        """
        scene = self.canvas.compile_scene()
        return export_scene_html(
            scene,
            filename,
            data_mode=data_mode,
            library_mode=library_mode,
            data_url=data_url,
            allowed_data_origins=tuple(allowed_data_origins),
            pack_small_layers=pack_small_layers,
        )

    def to_plotly(self):
        """Return a ``plotly.graph_objects.Figure`` for the bounded subset.

        This is the *fixed-viewport* Figure path: it renders only the native
        feature subset Plotly can express exactly (no text/label baselines,
        no arbitrary clip silhouettes, no subpixel markers). Scenes outside
        that subset raise ``NotImplementedError`` — use
        :meth:`export_html` for full-fidelity interactive output.

        Returns:
            ``plotly.graph_objects.Figure``
        """
        from starplot.interactive.native_plotly import render_native_figure

        return render_native_figure(self.canvas.compile_scene())


class InteractiveMapPlot(_InteractiveMixin, MapPlot):
    """MapPlot with interactive Plotly export.

    API is identical to :class:`~starplot.MapPlot`, with two additions:

    - :meth:`export_html` — export interactive HTML
    - :meth:`to_plotly` — return ``plotly.graph_objects.Figure``

    Example::

        p = InteractiveMapPlot(projection=Miller(), ra_min=60, ra_max=120,
                               dec_min=-10, dec_max=30)
        p.stars(where=[_.magnitude < 8])
        p.constellations()
        p.export("chart.png")
        p.export_html("chart.html")
    """


class InteractiveZenithPlot(_InteractiveMixin, ZenithPlot):
    """ZenithPlot with interactive Plotly export. API same as ZenithPlot."""


class InteractiveHorizonPlot(_InteractiveMixin, HorizonPlot):
    """HorizonPlot with interactive Plotly export. API same as HorizonPlot."""


class InteractiveOpticPlot(_InteractiveMixin, OpticPlot):
    """OpticPlot with interactive Plotly export. API same as OpticPlot."""


class InteractiveGalaxyPlot(_InteractiveMixin, GalaxyPlot):
    """GalaxyPlot with interactive Plotly export. API same as GalaxyPlot."""
