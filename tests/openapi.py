"""Check answers of the API against pulsewatch/api/openapi.yaml (AGENTS.md 5.12).

`check_answer` finds the operation of a request in the document and validates the answer
with the schema of its status code. Every object is closed for that: a key that the document
does not describe fails the test, so the document cannot fall behind the code. Clients must
not close them, since version 1 may get new keys.
"""

import functools
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

DOCUMENT = Path(__file__).resolve().parent.parent / "pulsewatch" / "api" / "openapi.yaml"
PREFIX = "/api/v1"
URI = "urn:pulsewatch:openapi"
METHODS = ("get", "post", "patch", "put", "delete")


@functools.cache
def document() -> dict[str, Any]:
    return yaml.safe_load(DOCUMENT.read_text(encoding="utf-8"))


def _close(schema: Any, *, open_top: bool = False) -> Any:
    """`schema` with unevaluatedProperties: false on every object, except on the parts of
    an allOf (they describe one object together) and where the document says otherwise."""
    if not isinstance(schema, dict):
        return schema
    closed = dict(schema)
    if "properties" in schema:
        closed["properties"] = {name: _close(part) for name, part in schema["properties"].items()}
    for key in ("items", "additionalProperties"):
        if isinstance(schema.get(key), dict):
            closed[key] = _close(schema[key])
    if "allOf" in schema:
        closed["allOf"] = [_close(part, open_top=True) for part in schema["allOf"]]
    for key in ("oneOf", "anyOf"):
        if key in schema:
            closed[key] = [_close(part) for part in schema[key]]
    describes_object = {"properties", "allOf", "$ref"} & schema.keys()
    explicit = {"additionalProperties", "unevaluatedProperties"} & schema.keys()
    if describes_object and not explicit and not open_top:
        closed["unevaluatedProperties"] = False
    return closed


def _closed_document() -> dict[str, Any]:
    closed = json.loads(json.dumps(document()))
    components = closed["components"]
    # Named schemas are closed where they are used: MonitorSettings is a part of an allOf.
    components["schemas"] = {
        name: _close(schema, open_top=True) for name, schema in components["schemas"].items()
    }
    responses = [*components["responses"].values()]
    for item in closed["paths"].values():
        for method in METHODS:
            responses += item.get(method, {}).get("responses", {}).values()
    for response in responses:
        for media in response.get("content", {}).values():
            media["schema"] = _close(media["schema"])
    return closed


@functools.cache
def _registry() -> Registry:
    return Registry().with_resource(URI, DRAFT202012.create_resource(_closed_document()))


@functools.cache
def _routes() -> list[tuple[re.Pattern[str], str]]:
    routes = []
    for template in document()["paths"]:
        pattern = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[0-9]+)", re.escape(PREFIX + template))
        routes.append((re.compile(pattern + r"\Z"), template))
    return routes


def operation(method: str, path: str) -> tuple[str, dict[str, Any] | None]:
    """The path template and the operation of a request; None for a method that the
    address does not answer."""
    path = urlsplit(path).path
    for pattern, template in _routes():
        if pattern.match(path):
            return template, document()["paths"][template].get(method.lower())
    raise AssertionError(f"{path} is not in openapi.yaml")


def _pointer(*parts: str) -> str:
    escaped = (part.replace("~", "~0").replace("/", "~1") for part in parts)
    return quote("/" + "/".join(escaped), safe="/~")


def check_answer(method: str, path: str, response: Any) -> None:
    """Fail unless the answer is one that openapi.yaml describes for this request."""
    if method.upper() in ("HEAD", "OPTIONS"):
        return
    template, found = operation(method, path)
    status = str(response.status_code)
    if found is None:  # answered by every address alike
        assert status == "405", f"{method} {template} is not in openapi.yaml"
        found = {"responses": {"405": {"$ref": "#/components/responses/Error"}}}
    key = status if status in found["responses"] else "default"
    assert key in found["responses"], f"{method} {template}: {status} is not described"
    pointer = _pointer("paths", template, method.lower(), "responses", key)
    described = found["responses"][key]
    if "$ref" in described:
        name = described["$ref"].rpartition("/")[2]
        pointer = _pointer("components", "responses", name)
        described = document()["components"]["responses"][name]
    content = described.get("content")
    if not content:
        assert response.content == b"", f"{method} {template}: {status} has no body"
        return
    media = response.headers.get("Content-Type", "").partition(";")[0].strip()
    assert media in content, f"{method} {template}: {status} is not {media}"
    if media != "application/json":
        return
    schema = {"$ref": f"{URI}#{pointer}/content/{_pointer('application/json')[1:]}/schema"}
    validator = Draft202012Validator(
        schema, registry=_registry(), format_checker=Draft202012Validator.FORMAT_CHECKER
    )
    errors = [
        f"{'/'.join(map(str, error.absolute_path))}: {error.message}"
        for error in validator.iter_errors(json.loads(response.content))
    ]
    assert not errors, f"{method} {template} ({status}) does not fit openapi.yaml: {errors}"
