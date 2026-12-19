"""Interactive version of examples/map_milky_way_stars.py

Identical draw/data/style calls; only the plot class import/constructor
changed (Interactive*Plot) plus export_html() added.
"""

from PIL import Image, ImageFilter

from starplot import Mollweide, _
from starplot.interactive import InteractiveMapPlot
from starplot.data.catalogs import BIG_SKY
from starplot.styles import PlotStyle, extensions

style = PlotStyle().extend(
    extensions.GRAYSCALE_DARK,
    extensions.MAP,
    extensions.FIGURE_TRANSPARENT,
)

p = InteractiveMapPlot(
    projection=Mollweide(),
    style=style,
    resolution=4800,
    scale=0.36,
)
p.stars(
    where=[_.magnitude < 12],
    where_labels=False,
    opacity_fn=lambda s: 0.9 if s.magnitude < 9 else 0.6,
    catalog=BIG_SKY,
    style__marker__stroke="#fff",
)
p.export("map_milky_way_stars.png")
p.export_html("map_milky_way_stars.html", data_mode="inline", library_mode="inline")

# apply a median filter to increase contrast
with Image.open("map_milky_way_stars.png") as img:
    filtered = img.filter(ImageFilter.MedianFilter(size=5))
    filtered.save("map_milky_way_stars.png")
