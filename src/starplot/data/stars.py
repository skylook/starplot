from functools import cache
from pathlib import Path

from ibis import _, row_number
from ibis.util import gen_name
from shapely import MultiPolygon, Polygon

from starplot.data import db
from starplot.data.catalogs import BIG_SKY_MAG11, Catalog, SpatialQueryMethod
from starplot.data.translations import LANGUAGE_NAME_COLUMNS, language_name_column
from starplot.settings import settings
from starplot.utils import apply_where, normalize_where


@cache
def table(
    con,
    catalog: Catalog | Path | str = BIG_SKY_MAG11,
    table_name="stars",
    language: str = "en-us",
):
    # Cached expressions must not bind to a view replaced by another catalog.
    # Generate once per cache entry; subsequent calls reuse the same relation.
    table_name = gen_name(table_name)
    if isinstance(catalog, Catalog):
        stars = catalog._load(connection=con, table_name=table_name)
    else:
        stars = con.read_parquet(str(catalog), table_name=table_name)

    designation_columns = ["name", "bayer", "flamsteed"] + LANGUAGE_NAME_COLUMNS
    designation_columns_missing = {
        col for col in designation_columns if col not in stars.columns
    }

    if designation_columns_missing and "hip" in stars.columns:
        designations = con.table("star_designations")
        designations = designations.mutate(
            name=getattr(designations, language_name_column(language))
        )
        stars_joined = stars.join(
            designations,
            stars.hip == designations.hip,
            how="left",
        )
        stars = stars_joined.select(*stars.columns, *designation_columns_missing)

    return stars


def secondary_components(catalog):
    """Map catalog PKs to stable HIP component numbers before sky/SQL filtering."""
    source = table(con=db.connect(), catalog=catalog, language=settings.language)
    if "hip" not in source.columns:
        return {}
    # A HIP can have multiple rows even without CCDM, or with identical TYC.
    # Big Sky renumbers PKs between editions, so use PK only to break ties.
    order = [
        source[name].asc(nulls_first=False)
        for name in ("ccdm", "tyc", "pk")
        if name in source.columns
    ]
    rank = row_number().over(group_by=source.hip, order_by=order) + 1
    ranked = source.filter(source.hip.notnull()).select(source.pk, component=rank)
    rows = ranked.filter(ranked.component > 1).to_pyarrow()
    return dict(zip(rows["pk"].to_pylist(), rows["component"].to_pylist()))


def load(
    catalog: Catalog | Path | str,
    extent: Polygon | MultiPolygon = None,
    filters=None,
    sql=None,
):
    filters = normalize_where(filters)
    con = db.connect()
    stars = table(con=con, catalog=catalog, language=settings.language)

    if (
        catalog.spatial_query_method == SpatialQueryMethod.HEALPIX.value
        and catalog.healpix_nside
        and extent is not None
    ):
        healpix_indices = catalog.healpix_ids_from_extent(extent)
        stars = stars.filter(stars.healpix_index.isin(healpix_indices))
        stars = con.create_table("stars_temp", obj=stars, temp=True, overwrite=True)

    stars = stars.mutate(
        geometry=_.geometry.cast("geometry"),  # cast WKB to geometry type
    )

    if extent:
        stars = stars.filter(stars.geometry.intersects(extent))

    if filters:
        stars = apply_where(stars, filters)

    if sql:
        result = stars.alias("_").sql(sql).select("pk").execute()
        pks = result["pk"].to_list()
        stars = stars.filter(_.pk.isin(pks))

    return stars.order_by("pk")
