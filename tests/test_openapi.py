"""The API document, pulsewatch/api/openapi.yaml, and what keeps it true (AGENTS.md 5.12).

The answers of the API tests are checked against it, see tests/openapi.py.
"""

import json
import re

import pytest
from django.conf import settings
from django.test import Client
from jsonschema import Draft202012Validator

from pulsewatch.accounts.tokens import create_token
from pulsewatch.api import urls as api_urls
from pulsewatch.api import views as api_views
from pulsewatch.monitors.models import Monitor
from tests.openapi import METHODS, check_answer, document

pytestmark = pytest.mark.django_db


@pytest.fixture
def headers(user):
    return {"Authorization": f"Bearer {create_token(user, 'Tests')[1]}"}


class Answer:
    """Just enough of a response for check_answer."""

    def __init__(self, status, body):
        self.status_code = status
        self.content = json.dumps(body).encode()
        self.headers = {"Content-Type": "application/json"}


def test_every_address_is_described_with_its_methods():
    routes = {}
    for pattern in api_urls.urlpatterns:
        template = "/" + re.sub(r"<int:\w+>", "{id}", str(pattern.pattern))
        view = pattern.callback.view_class
        routes[template] = {method for method in METHODS if hasattr(view, method)}

    described = {
        template: {method for method in METHODS if method in item}
        for template, item in document()["paths"].items()
    }
    assert routes == described


def test_every_operation_has_a_name_and_asks_for_a_token():
    names = []
    for item in document()["paths"].values():
        for method in METHODS:
            if method in item:
                names.append(item[method]["operationId"])
                assert "401" in item[method]["responses"], item[method]["operationId"]

    assert len(names) == len(set(names))


def test_the_schemas_are_valid():
    for schema in document()["components"]["schemas"].values():
        Draft202012Validator.check_schema(schema)


def test_every_reference_leads_somewhere():
    references = []

    def collect(node):
        if isinstance(node, dict):
            if "$ref" in node:
                references.append(node["$ref"])
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(document())

    assert references
    for reference in references:
        target = document()
        for part in reference.removeprefix("#/").split("/"):
            target = target[part]


def test_the_document_is_served(client, headers):
    response = client.get("/api/v1/openapi.json", headers=headers)

    assert response.status_code == 200
    check_answer("GET", "/api/v1/openapi.json", response)
    served = response.json()
    assert served["info"]["version"] == settings.PULSEWATCH_VERSION
    assert {**served, "info": document()["info"]} == document()


def test_unknown_addresses_of_the_api_answer_with_json(client, headers):
    response = client.get("/api/v1/nothing/", headers=headers)

    assert response.status_code == 404
    assert response.json() == {"error": "not_found", "detail": "Not found."}


def test_other_unknown_pages_stay_html(client):
    response = client.get("/nothing/")

    assert response.status_code == 404
    assert response["Content-Type"].startswith("text/html")


def test_server_errors_of_the_api_answer_with_json(headers, monkeypatch):
    def broken(self, request):
        raise RuntimeError("broken")

    monkeypatch.setattr(api_views.Root, "get", broken)
    client = Client(raise_request_exception=False)

    response = client.get("/api/v1/", headers=headers)

    assert response.status_code == 500
    body = {"error": "server_error", "detail": "Something went wrong on the server."}
    assert response.json() == body
    check_answer("GET", "/api/v1/", response)


# --- The checks themselves -----------------------------------------------------------------


def test_the_checks_refuse_keys_that_are_not_described():
    good = {"version": "1.0.0", "user": {"username": "alice", "role": "editor"}}
    check_answer("GET", "/api/v1/", Answer(200, good))

    for bad in (
        {**good, "extra": True},
        {**good, "user": {**good["user"], "extra": True}},
        {"version": "1.0.0"},
        {**good, "user": {"username": "alice", "role": "owner"}},
    ):
        with pytest.raises(AssertionError, match=r"does not fit openapi\.yaml"):
            check_answer("GET", "/api/v1/", Answer(200, bad))


def test_the_checks_close_combined_schemas_as_a_whole(client, headers, user):
    """A monitor is the allOf of its settings and the rest."""
    monitor = Monitor.objects.create(owner=user, name="Shop", url="https://shop.example.com/")
    url = f"/api/v1/monitors/{monitor.pk}/"
    data = client.get(url, headers=headers).json()
    check_answer("GET", url, Answer(200, data))

    with pytest.raises(AssertionError, match="extra"):
        check_answer("GET", url, Answer(200, {**data, "extra": True}))
    data.pop("in_maintenance")
    with pytest.raises(AssertionError, match="in_maintenance"):
        check_answer("GET", url, Answer(200, data))


def test_the_checks_refuse_addresses_that_are_not_described():
    with pytest.raises(AssertionError, match=r"is not in openapi\.yaml"):
        check_answer("GET", "/api/v1/nothing/", Answer(404, {}))
