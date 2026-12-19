"""Interactive version of examples/galaxy.py

Identical draw/data/style calls; only the plot class import/constructor
changed (Interactive*Plot) plus export_html() added.
"""

from starplot import _
from starplot.interactive import InteractiveGalaxyPlot
from starplot.styles import PlotStyle, extensions


style = PlotStyle().extend(
    extensions.BLUE_NIGHT,
    extensions.MAP,
    extensions.FIGURE_TRANSPARENT,
)

p = InteractiveGalaxyPlot(
    style=style,
    resolution=2000,
    scale=0.48,
)
p.gridlines()

p.galactic_equator(num_labels=1)
p.celestial_equator(num_labels=2)
p.ecliptic(num_labels=2)

p.milky_way()

p.stars(
    where=[_.magnitude < 6],
    where_labels=[False],
    style__marker__stroke="#c5c5c5",
)

p.open_clusters(
    where=[(_.magnitude < 16) | (_.magnitude.isnull())],
    where_labels=[False],
    where_true_size=[False],
)

p.export("galaxy.png")

p.export_html("galaxy.html", data_mode="inline", library_mode="inline")
