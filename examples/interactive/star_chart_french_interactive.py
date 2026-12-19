"""Interactive version of examples/star_chart_french.py

Identical draw/data/style calls; only the plot class import/constructor
changed (Interactive*Plot) plus export_html() added.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from starplot import Observer, settings, _
from starplot.interactive import InteractiveZenithPlot
from starplot.styles import PlotStyle, extensions

tz = ZoneInfo("Europe/Paris")
dt = datetime(2025, 11, 18, 21, 0, tzinfo=tz)

settings.language = "fr"

observer = Observer(
    dt=dt,
    lat=48.8575,  # Paris, France
    lon=2.3514,
)
p = InteractiveZenithPlot(
    observer=observer,
    style=PlotStyle().extend(
        extensions.BLUE_MEDIUM,
        extensions.FIGURE_TRANSPARENT,
    ),
)
p.horizon()
p.constellations()
p.stars(where=[_.magnitude < 4.86], where_labels=[_.magnitude < 2.4])
p.messier(
    where=[_.magnitude < 10],
    where_true_size=[False],
)
p.ecliptic()
p.celestial_equator()
p.milky_way()
p.constellation_labels()

p.export("star_chart_french.png")

p.export_html("star_chart_french.html", data_mode="inline", library_mode="inline")
