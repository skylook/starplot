"""Cached catalog expressions retain their own physical parquet relation."""

import pandas as pd
import pytest

from starplot.data import Catalog, db, dsos, stars


@pytest.mark.parametrize("loader", [stars, dsos], ids=["stars", "dsos"])
@pytest.mark.parametrize("same_schema", [False, True], ids=["reduced-schema", "same-schema"])
@pytest.mark.parametrize("catalog_type", [Catalog, str], ids=["catalog", "path"])
def test_cached_catalog_relations_survive_switching(
    tmp_path, loader, same_schema, catalog_type,
):
    first_path, second_path = tmp_path / "first.parquet", tmp_path / "second.parquet"
    first = {"pk": [1], "name": ["first"], "constellation_id": ["ori"]}
    second = {"pk": [2], "name": ["second"]}
    if loader is stars:
        first["hip"] = [101]
    if same_schema:
        second["constellation_id"] = ["cyg"]
        if loader is stars:
            second["hip"] = [202]
    pd.DataFrame(first).to_parquet(first_path, index=False)
    pd.DataFrame(second).to_parquet(second_path, index=False)
    first_catalog = catalog_type(path=first_path) if catalog_type is Catalog else str(first_path)
    second_catalog = catalog_type(path=second_path) if catalog_type is Catalog else str(second_path)
    connection = db.connect()
    first_table = loader.table(con=connection, catalog=first_catalog, language="en-us")
    assert first_table.select("pk", "name").execute().to_dict("list") == {
        "pk": [1], "name": ["first"],
    }
    second_table = loader.table(con=connection, catalog=second_catalog, language="en-us")
    assert second_table.select("pk", "name").execute().to_dict("list") == {
        "pk": [2], "name": ["second"],
    }
    for catalog, expected_table, expected in (
        (first_catalog, first_table, first),
        (second_catalog, second_table, second),
        (first_catalog, first_table, first),
    ):
        cached = loader.table(con=connection, catalog=catalog, language="en-us")
        assert cached is expected_table, "the fix must preserve cache reuse"
        assert cached.select(*expected).execute().to_dict("list") == expected
