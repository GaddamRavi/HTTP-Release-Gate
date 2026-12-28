"""Extract and compare JSON response shapes (field names and types only, never values)."""
import json

MAX_SHAPE_BYTES = 65536
FIELD_TYPES = ("string", "integer", "number", "boolean", "null", "object", "array")
_VALID_TYPES = set(FIELD_TYPES) - {"integer"}  # Shape snapshots group all numbers together.


def _json_type(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    raise ValueError(f"unsupported JSON value type: {type(value).__name__}")


def matches_field_type(value: object, expected: str) -> bool:
    # Shape snapshots deliberately do not distinguish integer from number.
    if expected == "integer":
        return type(value) is int
    return _json_type(value) == expected


def _type_set(node: dict) -> set[str]:
    kind = node["type"]
    return set(kind) if isinstance(kind, list) else {kind}


def _merge_object_fields(left_fields: dict, right_fields: dict) -> dict:
    merged: dict = {}
    all_keys = sorted(set(left_fields) | set(right_fields))
    for key in all_keys:
        in_left = key in left_fields
        in_right = key in right_fields
        if in_left and in_right:
            combined = _merge_shapes(left_fields[key], right_fields[key])
            if left_fields[key].get("optional") or right_fields[key].get("optional"):
                combined = {**combined, "optional": True}
            merged[key] = combined
        else:
            existing = left_fields[key] if in_left else right_fields[key]
            merged[key] = {**existing, "optional": True}
    return merged


def _merge_shapes(left: dict, right: dict) -> dict:
    types = _type_set(left) | _type_set(right)
    merged: dict = {"type": sorted(types) if len(types) > 1 else next(iter(types))}
    if "object" in types:
        if "fields" in left and "fields" in right:
            merged["fields"] = _merge_object_fields(left["fields"], right["fields"])
        else:
            merged["fields"] = dict(left.get("fields") or right.get("fields", {}))
    if "array" in types:
        left_items = left.get("items")
        right_items = right.get("items")
        if left_items is not None and right_items is not None:
            merged["items"] = _merge_shapes(left_items, right_items)
        else:
            merged["items"] = left_items if left_items is not None else right_items
    return merged


def extract_shape(data: object) -> dict:
    """Build a JSON-serializable shape tree containing only field names and types."""
    kind = _json_type(data)
    if kind == "object":
        assert isinstance(data, dict)
        return {
            "type": "object",
            "fields": {str(k): extract_shape(v) for k, v in sorted(data.items())},
        }
    if kind == "array":
        assert isinstance(data, list)
        if not data:
            return {"type": "array", "items": None}
        merged = extract_shape(data[0])
        for item in data[1:]:
            merged = _merge_shapes(merged, extract_shape(item))
        return {"type": "array", "items": merged}
    return {"type": kind}


def _format_type(kind: object) -> str:
    if isinstance(kind, list):
        return "|".join(kind)
    return str(kind)


def diff_shapes(expected: dict, actual: dict, ignore: set[str] | None = None, prefix: str = "") -> list[str]:
    """Compare expected and actual shapes. Blocks missing fields and changed types; allows new fields."""
    ignored = ignore or set()
    if prefix and prefix in ignored:
        return []
    exp_types = _type_set(expected)
    act_types = _type_set(actual)
    if not act_types.issubset(exp_types):
        label = prefix or "<root>"
        return [f"{label}  was {_format_type(expected['type'])}, now {_format_type(actual['type'])}"]
    drifts: list[str] = []
    if "object" in exp_types and "object" in act_types:
        exp_fields = expected.get("fields", {})
        act_fields = actual.get("fields", {})
        for key, exp_child in exp_fields.items():
            child_path = f"{prefix}.{key}" if prefix else key
            if child_path in ignored:
                continue
            is_optional = bool(exp_child.get("optional"))
            if key not in act_fields:
                if not is_optional:
                    drifts.append(f"{child_path}  missing")
                continue
            act_child = act_fields[key]
            if not is_optional and act_child.get("optional"):
                drifts.append(f"{child_path}  missing")
                continue
            drifts.extend(diff_shapes(exp_child, act_child, ignored, child_path))
    if "array" in exp_types and "array" in act_types:
        exp_items = expected.get("items")
        act_items = actual.get("items")
        if exp_items is not None and act_items is not None:
            item_path = f"{prefix}[]" if prefix else "[]"
            drifts.extend(diff_shapes(exp_items, act_items, ignored, item_path))
    return drifts


def _validate_shape_node(node: object, path: str = "<root>") -> None:
    if not isinstance(node, dict):
        raise TypeError(f"invalid shape at {path}: expected object")
    kind = node.get("type")
    if isinstance(kind, str):
        if kind not in _VALID_TYPES:
            raise ValueError(f"invalid shape at {path}: unknown type {kind!r}")
        types = {kind}
    elif isinstance(kind, list) and kind and all(isinstance(t, str) and t in _VALID_TYPES for t in kind):
        types = set(kind)
    else:
        raise ValueError(f"invalid shape at {path}: 'type' must be a valid JSON type or list of types")
    if "optional" in node and not isinstance(node["optional"], bool):
        raise ValueError(f"invalid shape at {path}: 'optional' must be a boolean")
    if "object" in types:
        fields = node.get("fields")
        if not isinstance(fields, dict) or any(not isinstance(k, str) for k in fields):
            raise ValueError(f"invalid shape at {path}: object shape requires a 'fields' mapping")
        for key, child in fields.items():
            _validate_shape_node(child, f"{path}.{key}" if path != "<root>" else key)
    if "array" in types:
        if "items" not in node:
            raise ValueError(f"invalid shape at {path}: array shape requires an 'items' field")
        if node["items"] is not None:
            _validate_shape_node(node["items"], f"{path}[]" if path != "<root>" else "[]")


def load_shape(filename: str) -> dict:
    """Load and validate a saved response shape JSON file."""
    try:
        with open(filename, "rb") as source:
            raw = source.read(MAX_SHAPE_BYTES + 1)
        if len(raw) > MAX_SHAPE_BYTES:
            raise ValueError("shape file exceeds 64 KiB")
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError(f"invalid shape file: {exc}") from None
    try:
        _validate_shape_node(data)
    except TypeError as exc:
        raise ValueError(str(exc)) from None
    return data


def save_shape(filename: str, shape: dict) -> None:
    """Write a shape JSON file without overwriting an existing file."""
    with open(filename, "x", encoding="utf-8") as output:
        json.dump(shape, output, indent=2, sort_keys=True)
        output.write("\n")
