# <img src="https://raw.githubusercontent.com/steveberardi/starplot/main/docs/images/starplot-header.svg" width="360" alt="Starplot">
![Python](https://img.shields.io/pypi/pyversions/starplot?style=for-the-badge&color=6388b0)
![PyPI](https://img.shields.io/pypi/v/starplot?style=for-the-badge&color=57a8a8)
![License](https://img.shields.io/github/license/steveberardi/starplot?style=for-the-badge&color=8b63b0)
![GitHub Workflow Status](https://img.shields.io/github/actions/workflow/status/steveberardi/starplot/test.yml?style=for-the-badge&color=88b063)

**Starplot** is a Python library for creating star charts and maps of the sky

- **Maps** - including 10+ customizable projections
- **Zenith Charts** - shows the entire sky at a specific time and place
- **Horizon Charts** - shows the horizon at a specific time and place
- **Optic Simulations** - shows what you'll see through an optic (e.g. telescope) at a specific time and place
- **Galactic Charts** - shows a Mollweide projection in galactic coordinates
- **Planets and Deep Sky Objects (DSOs)** - with support for plotting their true extent
- **Comets and Satellites** - easy trajectory plotting
- **Custom Styles** - for all objects and with 8+ built-in themes
- **Export to SVG or PNG** - with easy scaling for png exports
- **Interactive web charts** - Plotly HTML with pan, zoom, hover and selection in this fork
- **Image overlays** - given a set of control points
- **Data Backend** - powered by DuckDB + Ibis for fast object lookup
- **Custom Data Catalogs** - with helpers for building and optimizing
- **Label Collision Avoidance** - ensuring all labels are readable
- **Localization** - label translations for Chinese, Dutch, French, German, Italian, Lithuanian, Persian, and Spanish

## Examples
*Zenith chart of the stars from a specific time and place:*
![starchart](https://starplot.dev/images/examples/star_chart_basic.png)

*Map around the constellation Orion:*
![map-orion](https://starplot.dev/images/examples/map_orion.png)

*Horizon at a specific time and place:*
![horizon-plot](https://starplot.dev/images/examples/horizon_gradient.png)

*Andromeda Galaxy image overlay, as seen through a refractor telescope from a specific time and place:*
![optic-image](https://starplot.dev/images/examples/optic_image_overlay.png)

## Basic Usage

To create a star chart for tonight's sky as seen from [Palomar Mountain](https://en.wikipedia.org/wiki/Palomar_Mountain) in California:

```python
from datetime import datetime
from zoneinfo import ZoneInfo

from starplot import ZenithPlot, Observer, styles, _

tz = ZoneInfo("America/Los_Angeles")
dt = datetime.now(tz).replace(hour=22)

observer = Observer(
    dt=dt,
    lat=33.363484,
    lon=-116.836394,
)

p = ZenithPlot(
    observer=observer,
    style=styles.PlotStyle().extend(
        styles.extensions.BLUE_MEDIUM,
    ),
    resolution=4096,
)
p.constellations()
p.stars(where=[_.magnitude < 4.6])
p.constellation_labels()
p.horizon()
p.export("starchart.svg")
```

## Interactive web charts in this fork

Install from this checkout with `python -m pip install ".[interactive]"`.
In the example above, import `InteractiveZenithPlot` as `ZenithPlot`
from `starplot.interactive` instead of importing `ZenithPlot` from `starplot`.
Keep the drawing calls and add:

```python
p.export_html("starchart.html", data_mode="inline", library_mode="inline")
```

For larger charts, use `p.export_html("starchart.html", library_mode="directory")`
and run `starplot serve starchart.scene`. See the [interactive guide](docs/interactive.md)
for migration from the Matplotlib-based fork, remote delivery and the limits
of standalone Plotly figures, or browse the [converted examples](examples/interactive/).

## Documentation

[Skylook 0.23.1 documentation](https://skylook.github.io/starplot/) ·
[25 live Plotly examples](https://skylook.github.io/starplot/gallery/) ·
[Upstream documentation](https://starplot.dev)

### Building the fork's GitHub Pages site

Use the repository root, a development environment with the interactive and
documentation dependencies (`uv sync --all-groups --all-extras`), Cairo and Node 24.
Activate the environment first. On a fresh checkout, run `make dev`, then
`make examples tutorial docs-references` to prepare the catalogs, thumbnails,
tutorial and reference assets. Keep generated files out of the source commit.

To generate a fresh set of charts from the same checkout (macOS/Linux):

```sh
export PYTHONPATH="$PWD/src"
export STARPLOT_DATA_PATH="$PWD/data"
charts=$(mktemp -d)
for script in "$PWD"/examples/interactive/*_interactive.py; do
    (cd "$charts" && python "$script") || break
done
make docs-pages CHARTS="$charts"
```

Alternatively pass an existing directory of trusted, reviewed inline HTML
exports to `make docs-pages CHARTS=/path/to/exports`. The Gemini example writes
`gem.html`. Keep exports outside `site/`. Use regular HTML files, not symlinks,
and do not symlink the output directory.
The target rebuilds `site/` from scratch and splits large Arrow
payloads into integrity-checked scripts without sampling. Verify the gallery
with `python -m http.server --directory site` at <http://localhost:8000/gallery/>.
Only publish a successful build's **contents**, including `.nojekyll`, to the
root of `skylook/starplot:gh-pages`. The upstream `Publish Docs` workflow targets
different infrastructure; do not run it for this fork.


## Getting Help / Updates

- Chat with other starplotters on our [Discord server](https://discord.gg/WewJJjshFu)
- [Follow us on Bluesky](https://bsky.app/profile/starplot.dev)
- [Join our newsletter](https://buttondown.com/starplot)
- [See more examples at Starplotting.com](https://starplotting.com/)

## Contributing

Contributing to Starplot is welcome and very much appreciated! Please see [here](CONTRIBUTING.md) for details.

## Coming Soon
- 🧮 Coordinate system helpers
- 🌑 Planet moons
- ✴️ Custom markers
- 😄 🔭 Clear skies

See more details on the [Public Roadmap](https://trello.com/b/sUksygn4/starplot-roadmap)

## Related Repositories

- [starplot-bigsky](https://github.com/steveberardi/starplot-bigsky)
- [starplot-constellations](https://github.com/steveberardi/starplot-constellations)
- [starplot-ongc](https://github.com/steveberardi/starplot-ongc)
- [starplot-hyg](https://github.com/steveberardi/starplot-hyg)
- [starplot-gaia-dr3](https://github.com/steveberardi/starplot-gaia-dr3)
- [starplot-hyperleda](https://github.com/steveberardi/starplot-hyperleda)
- [starplot-milkyway](https://github.com/steveberardi/starplot-milkyway)

## License
[MIT License](https://github.com/steveberardi/starplot/blob/main/LICENSE)
