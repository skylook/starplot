"""Interactive version of examples/star_chart_basic.py

Identical draw/data/style calls; only the plot class import/constructor
changed (Interactive*Plot) plus export_html() added.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from starplot import Observer, _
from starplot.interactive import InteractiveZenithPlot
from starplot.styles import PlotStyle, extensions

tz = ZoneInfo("America/Los_Angeles")
dt = datetime(2023, 7, 13, 22, 0, tzinfo=tz)  # July 13, 2023 at 10pm PT

observer = Observer(
    dt=dt,
    lat=33.363484,
    lon=-116.836394,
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
p.stars(where=[_.magnitude < 4.6], where_labels=[_.magnitude < 2.4])
p.constellation_labels()

p.export("star_chart_basic.png")

p.export_html("star_chart_basic.html", data_mode="inline", library_mode="inline")
