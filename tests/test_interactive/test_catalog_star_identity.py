"""Source catalog components must survive filtering and scene transport."""

import starplot as sp
from starplot.data.catalogs import BIG_SKY, BIG_SKY_MAG11
from starplot.interactive import InteractiveMapPlot


def test_hip_components_survive_catalog_changes_and_single_component_filters():
    chart = InteractiveMapPlot(
        projection=sp.Miller(), ra_min=0, ra_max=360, dec_min=-80, dec_max=80
    )
    expected = {
        "6290-679-3": "hip:93072",
        "6290-679-2": "hip:93072:component:2",
        "7291-1949-1": "hip:67626",
        "7291-1949-2": "hip:67626:component:2",
        "1472-1436-1": "hip:69673",
        "1472-1436-2": "hip:69673:component:2",
    }
    for catalog in (BIG_SKY_MAG11, BIG_SKY):
        stars = sp.Star.find(catalog=catalog, where="hip in (93072,67626,69673)")
        rows = chart._star_metadata(stars, catalog)
        assert {s.tyc: row["object_id"] for s, row in zip(stars, rows)} == expected
    chart.stars(where="tyc = '6290-679-2'", size_fn=lambda star: 12)
    ids = [
        str(value)
        for layer in chart.compile_scene().layers
        if "object_id" in layer.hover_fields
        for value in layer.data["object_id"]
    ]
    assert ids == [expected["6290-679-2"]]
