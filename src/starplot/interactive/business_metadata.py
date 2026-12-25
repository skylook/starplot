"""Bounded, explicit business values; deliberately not a general JSON schema."""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np

SCHEMA_STYLE_KEY = "_business_metadata_schema"
SAFE_INTEGER = 2**53 - 1
GEOMETRY_NAMES = frozenset(
    [
        "x",
        "y",
        "size",
        "color_index",
        "opacity",
        "symbol_index",
        "path_id",
        "polygon_id",
        "ring_id",
        "vertex_index",
        "style_id",
        "rotation",
        "x_offset",
        "y_offset",
        "width",
    ]
)
_DENIED = frozenset({"__proto__", "prototype", "constructor"})
_CANONICAL_NUMBERS = frozenset({"ra", "dec", "magnitude"})
_CANONICAL_STRINGS = frozenset(
    ["object_id", "name", "type", "bayer", "constellation", "dso_type"]
)


def _identifier(value):
    if (
        not isinstance(value, str)
        or value in _DENIED
        or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", value)
    ):
        raise ValueError("business metadata requires safe identifiers")
    return value


@dataclass(frozen=True, init=False)
class BusinessMetadataSchema:
    """Immutable exact field descriptors, in caller-declared field order."""

    fields: tuple

    def __init__(self, fields):
        if not isinstance(fields, (list, tuple)) or not 1 <= len(fields) <= 32:
            raise ValueError("business metadata requires 1..32 fields")
        admitted = []
        names = set()
        maps = 0
        for field in fields:
            if not isinstance(field, Mapping):
                raise ValueError("metadata field must be a mapping")  # noqa: TRY004 - schema validation uses ValueError
            name = _identifier(field.get("name"))
            kind = field.get("kind")
            expected = (
                {"name", "kind", "keys"}
                if kind == "boolean-map"
                else {"name", "kind", "nullable"}
            )
            if set(field) != expected or name in names or name in GEOMETRY_NAMES:
                raise ValueError("metadata field has invalid keys or a colliding name")
            names.add(name)
            if kind == "boolean-map":
                maps += 1
                keys = field["keys"]
                if not isinstance(keys, (list, tuple)) or not 1 <= len(keys) <= 32:
                    raise ValueError("boolean-map requires 1..32 keys")
                keys = tuple(_identifier(key) for key in keys)
                if len(set(keys)) != len(keys) or maps > 1:
                    raise ValueError("duplicate map keys or more than one boolean-map")
                descriptor = dict(name=name, kind=kind, keys=keys)
            else:
                if (
                    kind not in {"number", "safe-integer", "string", "boolean"}
                    or type(field["nullable"]) is not bool
                ):
                    raise ValueError("unsupported metadata kind or nullable flag")
                descriptor = dict(name=name, kind=kind, nullable=field["nullable"])
            if (name in _CANONICAL_NUMBERS and kind != "number") or (
                name in _CANONICAL_STRINGS and kind != "string"
            ):
                raise ValueError("canonical metadata has incompatible logical type")
            admitted.append(MappingProxyType(descriptor))
        object.__setattr__(self, "fields", tuple(admitted))

    def descriptors(self):
        return [
            {
                key: list(value) if key == "keys" else value
                for key, value in field.items()
            }
            for field in self.fields
        ]

    def field(self, name):
        return next((field for field in self.fields if field["name"] == name), None)

    def value(self, field, value):
        if isinstance(value, np.generic):
            value = value.item()
        kind = field["kind"]
        if value is None:
            if field.get("nullable", False):
                return None
            raise ValueError(f"metadata {field['name']} is not nullable")
        if kind == "boolean-map":
            if not isinstance(value, Mapping) or set(value) != set(field["keys"]):
                raise ValueError("boolean-map must have exactly the declared keys")
            result = {}
            for key in field["keys"]:
                child = (
                    value[key].item()
                    if isinstance(value[key], np.generic)
                    else value[key]
                )
                if type(child) is not bool:
                    raise ValueError("boolean-map children must be booleans")
                result[key] = child
            return MappingProxyType(result)
        if kind == "string":
            if type(value) is not str or len(value.encode("utf-8")) > 65536:
                raise ValueError("metadata string is invalid or exceeds 64 KiB")
        elif kind == "boolean":
            if type(value) is not bool:
                raise ValueError("metadata boolean requires a bool")
        else:
            if type(value) not in {int, float} or not math.isfinite(value):
                raise ValueError("metadata number must be finite and not boolean")
            if type(value) is int and abs(value) > SAFE_INTEGER:
                raise ValueError("metadata integer exceeds JavaScript safe range")
            if kind == "safe-integer" and (
                type(value) is not int or abs(value) > SAFE_INTEGER
            ):
                raise ValueError("safe-integer metadata requires a safe integer")
            if kind == "number":
                value = float(value)
        return value

    def snapshot_rows(self, rows):
        names = {field["name"] for field in self.fields}
        result = []
        for row in rows:
            if not isinstance(row, Mapping) or set(row) != names:
                raise ValueError("metadata rows must have exactly the declared fields")
            result.append(
                MappingProxyType(
                    {
                        field["name"]: self.value(field, row[field["name"]])
                        for field in self.fields
                    }
                )
            )
        return tuple(result)

    def columns(self, rows):
        rows = self.snapshot_rows(rows)
        columns = {}
        for field in self.fields:
            dtype = (
                object
                if field.get("nullable") or field["kind"] == "boolean-map"
                else {
                    "number": np.float64,
                    "safe-integer": np.int64,
                    "boolean": np.bool_,
                    "string": np.str_,
                }[field["kind"]]
            )
            # NumPy Unicode scalars trim terminal NULs. Keep ordinary strings
            # compact, but preserve such admitted strings in owned O storage.
            if field["kind"] == "string" and not field["nullable"] and any(
                row[field["name"]].endswith("\0") for row in rows
            ):
                dtype = object
            columns[field["name"]] = np.asarray(
                [row[field["name"]] for row in rows], dtype=dtype
            )
        return columns
