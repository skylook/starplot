"""v0.21 snapshot 3ed4980: horizon_sgr_interactive.py without file exports."""

from datetime import datetime
from zoneinfo import ZoneInfo

from starplot import Observer, _
from starplot.interactive import InteractiveHorizonPlot
from starplot.styles import PlotStyle, extensions

style = PlotStyle().extend(
    extensions.BLUE_MEDIUM,
    extensions.HORIZON,
)

dt = datetime(2024, 8, 30, 21, 0, 0, 0, tzinfo=ZoneInfo("US/Pacific"))

observer = Observer(
    dt=dt,
    lat=36.606111,  # Lone Pine, California
    lon=-118.079444,
)

p = InteractiveHorizonPlot(
    altitude=(0, 60),
    azimuth=(135, 225),
    observer=observer,
    style=style,
    resolution=4000,
    scale=0.9,
)

p.constellations()
p.milky_way()

p.stars(where=[_.magnitude < 5], where_labels=[_.magnitude < 2])
p.messier(where=[_.magnitude < 11], where_true_size=[False])

p.constellation_labels()
p.gridlines()  # azimuth labels default to cardinal directions: "SOUTH" at 180
