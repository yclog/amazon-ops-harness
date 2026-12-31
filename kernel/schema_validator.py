"""Strict JSON parsing (rejecting duplicate keys) and recursive schema/unit validator."""

import json
from typing import Any


class DuplicateJsonKeyError(ValueError):
    """Raised when a JSON object contains duplicate keys."""


class SchemaValidationError(ValueError):
    """Raised when a payload violates its versioned contract schema."""


def _no_duplicate_keys_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise DuplicateJsonKeyError(f"Duplicate JSON key detected: {k!r}")
        obj[k] = v
    return obj


def loads_strict_json(raw: str) -> Any:
    """Parse JSON strictly, rejecting duplicate object keys (prevents SQLite vs Python divergence)."""
    return json.loads(raw, object_pairs_hook=_no_duplicate_keys_hook)


def _matches_single_type(val: Any, expected: str) -> bool:
    if expected == "null":
        return val is None
    if expected == "boolean":
        return isinstance(val, bool)
    if expected == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected == "string":
        return isinstance(val, str)
    if expected == "array":
        return isinstance(val, list)
    if expected == "object":
        return isinstance(val, dict)
    return True


def _validate_value(val: Any, rule: dict[str, Any], path: str) -> None:
    expected_type = rule.get("type")
    if expected_type is not None:
        type_list = expected_type if isinstance(expected_type, list) else [expected_type]
        if not any(_matches_single_type(val, t) for t in type_list):
            raise SchemaValidationError(
                f"Field {path!r} expected type {type_list}, got {type(val).__name__} ({val!r})"
            )

    if "enum" in rule and val not in rule["enum"]:
        raise SchemaValidationError(f"Field {path!r} value {val!r} not in allowed enum {rule['enum']}")

    if val is None:
        return

    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if "minimum" in rule and val < rule["minimum"]:
            raise SchemaValidationError(f"Field {path!r} value {val} < minimum {rule['minimum']}")
        if "maximum" in rule and val > rule["maximum"]:
            raise SchemaValidationError(f"Field {path!r} value {val} > maximum {rule['maximum']}")

    if isinstance(val, str):
        if "minLength" in rule and len(val) < rule["minLength"]:
            raise SchemaValidationError(f"Field {path!r} length {len(val)} < minLength {rule['minLength']}")

    if isinstance(val, list):
        if "minItems" in rule and len(val) < rule["minItems"]:
            raise SchemaValidationError(f"Field {path!r} length {len(val)} < minItems {rule['minItems']}")
        item_rule = rule.get("items")
        if isinstance(item_rule, dict):
            for idx, elem in enumerate(val):
                _validate_value(elem, item_rule, f"{path}[{idx}]")

    if isinstance(val, dict):
        required = rule.get("required", [])
        for key in required:
            if key not in val:
                full_key = f"{path}.{key}" if path != "$" else key
                raise SchemaValidationError(f"Missing required field: {full_key!r}")

        props = rule.get("properties", {})
        if rule.get("additionalProperties", True) is False:
            extra = sorted(set(val.keys()) - set(props.keys()))
            if extra:
                raise SchemaValidationError(f"Unexpected extra fields disallowed at {path!r}: {extra}")

        for key, subval in val.items():
            if key in props:
                subpath = f"{path}.{key}" if path != "$" else key
                _validate_value(subval, props[key], subpath)


def validate_against_schema(data: Any, schema: dict[str, Any]) -> None:
    """Recursively validate payload against a versioned JSON contract schema."""
    if not isinstance(data, dict):
        raise SchemaValidationError(f"Expected object payload, got {type(data).__name__}")
    root_rule = dict(schema)
    root_rule.setdefault("type", "object")
    _validate_value(data, root_rule, "$")


def check_unit_compatibility(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    explicit_converter_fields: set[str] | None = None,
) -> list[str]:
    """Return list of incompatible unit/meaning changes between two schema versions."""
    converters = explicit_converter_fields or set()
    issues: list[str] = []
    old_props = old_schema.get("properties", {})
    new_props = new_schema.get("properties", {})
    for field_name, old_rule in old_props.items():
        if field_name not in new_props:
            continue
        new_rule = new_props[field_name]
        old_unit = old_rule.get("unit")
        new_unit = new_rule.get("unit")
        if old_unit and new_unit and old_unit != new_unit and field_name not in converters:
            issues.append(
                f"Unit mismatch on field {field_name!r}: {old_unit!r} -> {new_unit!r} without explicit converter"
            )
        old_meaning = old_rule.get("meaning")
        new_meaning = new_rule.get("meaning")
        if old_meaning and new_meaning and old_meaning != new_meaning and field_name not in converters:
            issues.append(
                f"Meaning redefinition on field {field_name!r}: {old_meaning!r} -> {new_meaning!r} without explicit migration"
            )
    return issues
