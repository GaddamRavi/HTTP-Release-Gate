"""Extract and compare JSON response shapes (field names and types only, never values)."""
import json

MAX_SHAPE_BYTES = 65536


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


def _merge_shapes(left: dict, right: dict) -> dict:
    if left["type"] != right["type"]:
        types = set(left["type"] if isinstance(left["type"], list) else [left["type"]])
        types.update(right["type"] if isinstance(right["type"], list) else [right["type"]])
        return {"type": sorted(types)}
    if left["type"] == "object":
        merged = dict(left["fields"])
        for key, schema in right["fields"].items():
            merged[key] = _merge_shapes(merged[key], schema) if key in merged else schema
        return {"type": "object", "fields": dict(sorted(merged.items()))}
    if left["type"] == "array":
        if left["items"] is None:
            return right
        if right["items"] is None:
            return left
        return {"type": "array", "items": _merge_shapes(left["items"], right["items"])}
    return left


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
    if expected["type"] != actual["type"]:
        label = prefix or "<root>"
        return [f"{label}  was {_format_type(expected['type'])}, now {_format_type(actual['type'])}"]
    drifts: list[str] = []
    if expected["type"] == "object":
        exp_fields = expected.get("fields", {})
        act_fields = actual.get("fields", {})
        for key, exp_child in exp_fields.items():
            child_path = f"{prefix}.{key}" if prefix else key
            if child_path in ignored:
                continue
            if key not in act_fields:
                drifts.append(f"{child_path}  missing")
            else:
                drifts.extend(diff_shapes(exp_child, act_fields[key], ignored, child_path))
    elif expected["type"] == "array":
        exp_items = expected.get("items")
        act_items = actual.get("items")
        if exp_items is not None and act_items is not None:
            item_path = f"{prefix}[]" if prefix else "[]"
            drifts.extend(diff_shapes(exp_items, act_items, ignored, item_path))
    return drifts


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
    if not isinstance(data, dict) or "type" not in data:
        raise ValueError("shape file must contain a JSON object with a 'type' field")
    return data


def save_shape(filename: str, shape: dict) -> None:
    """Write a shape JSON file without overwriting an existing file."""
    with open(filename, "x", encoding="utf-8") as output:
        json.dump(shape, output, indent=2, sort_keys=True)
        output.write("\n")
