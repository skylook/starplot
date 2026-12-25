"""Interactive version of examples/map_orion.py

Identical draw/data/style calls; only the plot class import/constructor
changed (Interactive*Plot) plus export_html() added.
"""

from starplot import Miller, _
from starplot.interactive import InteractiveMapPlot
from starplot.styles import PlotStyle, extensions

style = PlotStyle().extend(
    extensions.BLUE_MEDIUM,
    extensions.MAP,
)
style.figure.padding = 40

p = InteractiveMapPlot(
    projection=Miller(),
    ra_min=3.6 * 15,
    ra_max=7.8 * 15,
    dec_min=-15.2,
    dec_max=26,
    style=style,
    resolution=3600,
    autoscale=True,
)
p.gridlines()
p.constellations()
p.constellation_borders()

p.stars(where=[_.magnitude < 8], bayer_labels=True, where_labels=[_.magnitude < 5])

p.open_clusters(
    where=[(_.magnitude < 9) | (_.magnitude.isnull())],
    where_labels=[False],
    where_true_size=[
        _.size > 1
    ],  # only plot larger clusters as their true apparent size
)

p.nebula(
    where=[(_.magnitude < 9) | (_.magnitude.isnull())],
)

p.constellation_labels()
p.milky_way()
p.ecliptic()

p.export("map_orion.png")

p.export_html("map_orion.html", data_mode="inline", library_mode="inline")
