"""Exercise the object factory and its native and interactive catalog paths."""

from starplot import MapPlot, Miller
from starplot.interactive import InteractiveMapPlot
from starplot.models.base import SkyObject


def test_map_factory_preserves_native_default_and_forwards_backend(tmp_path):
    source = SkyObject(ra=200.0, dec=10.0)
    native = source.create_map(20, 20, projection=Miller(), resolution=320)
    interactive = source.create_map(
        20, 20, projection=Miller(), resolution=320, plot_class=InteractiveMapPlot
    )
    try:
        assert type(native) is MapPlot
        assert type(interactive) is InteractiveMapPlot
        assert interactive.canvas.render() == native.canvas.render()
        interactive.export_html(tmp_path / "map.html", data_mode="inline")
    finally:
        native.ephemeris.close()
        interactive.ephemeris.close()


def test_native_stars_avoid_per_row_identity_allocation(monkeypatch):
    def unnecessary(*args):
        raise AssertionError("static stars should not allocate interactive metadata")

    native = MapPlot(projection=Miller(), resolution=320)
    try:
        monkeypatch.setattr(native, "_object_metadata", unnecessary)
        native.stars(where="magnitude < 4", where_labels=False)
        assert len(native.objects.stars) > 0
    finally:
        native.ephemeris.close()
