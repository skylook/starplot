"""Interactive version of examples/map_big_dipper.py

Identical draw/data/style calls; only the plot class import/constructor
changed (Interactive*Plot) plus export_html() added.
"""

from starplot import StereoNorth, _
from starplot.interactive import InteractiveMapPlot
from starplot.styles import PlotStyle, extensions

style = PlotStyle().extend(
    extensions.BLUE_DARK,
    extensions.MAP,
)

p = InteractiveMapPlot(
    projection=StereoNorth(),
    ra_min=10.75 * 15,
    ra_max=14.2 * 15,
    dec_min=47,
    dec_max=65,
    style=style,
    resolution=2000,
)
p.stars(
    where=[
        _.magnitude < 3.6,
        _.dec > 45,
        _.dec < 64,
    ],
    size_fn=lambda s: 92,  # make stars a constant size
    style__marker__symbol="star",
    style__marker__fill="hsl(59, 100%, 51%)",
    style__label__font_size=28,
    style__label__font_weight=400,
    style__label__opacity=0.7,
)
p.export("map_big_dipper.png")
p.export_html("map_big_dipper.html", data_mode="inline", library_mode="inline")
