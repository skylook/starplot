"""Interactive version of examples/optic_m45.py

Identical draw/data/style calls; only the plot class import/constructor
changed (Interactive*Plot) plus export_html() added.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from starplot import DSO, Observer, _
from starplot.interactive import InteractiveOpticPlot
from starplot.callables import color_by_bv_gradient
from starplot.models import Refractor
from starplot.styles import PlotStyle, extensions

dt = datetime(2023, 12, 16, 21, 0, 0, tzinfo=ZoneInfo("US/Pacific"))

style = PlotStyle().extend(
    extensions.GRAYSCALE_DARK,
    extensions.OPTIC,
)

observer = Observer(
    dt=dt,
    lat=33.363484,
    lon=-116.836394,
)

m45 = DSO.get(m="45")
p = InteractiveOpticPlot(
    # M45
    ra=m45.ra,
    dec=m45.dec,
    observer=observer,
    # Refractor Telescope
    optic=Refractor(
        focal_length=430,
        eyepiece_focal_length=11,
        eyepiece_fov=82,
    ),
    style=style,
)
p.stars(
    where=[_.magnitude < 11],
    color_fn=color_by_bv_gradient,
)
p.export("optic_m45.png")
p.export_html("optic_m45.html", data_mode="inline", library_mode="inline")
