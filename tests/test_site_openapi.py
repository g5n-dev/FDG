"""OpenAPI projection is static. Test documents contain synthetic declarations only."""

import json
from copy import deepcopy

import pytest

from fdg.site_openapi import page_links, parse_openapi


def reference(name, section="schemas"):
    return {"$ref": f"#/components/{section}/{name}"}


def content(schema, **extra):
    return {"content": {"application/json": {"schema": schema}}, **extra}


def param(name, kind="string", where="query", **extra):
    return {"in": where, "name": name, "schema": {"type": kind}, **extra}


def document():
    case = {
        "type": "object",
        "required": ["id", "subject", "note"],
        "properties": {
            "id": {"type": "integer", "format": "int64", "readOnly": True},
            "subject": {
                "type": "string",
                "default": "REMOVE-ME",
                "enum": ["REMOVE-ME"],
            },
            "note": {"type": "string", "writeOnly": True, "example": "REMOVE-ME"},
            "meta": {"type": "object", "additionalProperties": {"type": "number"}},
            "status": {"type": ["null", "integer", "string"]},
            "start.date": {"type": "string", "format": "date-time"},
            "events": {"type": "array", "items": reference("Event")},
        },
    }
    path_item = {
        "parameters": [reference("Record", "parameters"), param("limit")],
        "post": {
            "operationId": "updateTicket",
            "security": [{"REMOVE-ME": []}],
            "parameters": [
                param("limit", "integer"),
                param("X-Trace", where="header"),
                param("session", where="cookie", example="REMOVE-ME"),
            ],
            "requestBody": reference("Change", "requestBodies"),
            "responses": {
                "default": content({"type": "string"}),
                "4XX": content(
                    {"type": "object", "properties": {"错误类型": {"type": "string"}}}
                ),
                "200": reference("Ok", "responses"),
            },
        },
        "delete": {"responses": {"204": {"description": "REMOVE-ME"}}},
    }
    return {
        "openapi": "3.1.0",
        "info": {"title": "REMOVE-ME", "description": "REMOVE-ME"},
        "servers": [{"url": "https://REMOVE-ME.invalid"}],
        "components": {
            "schemas": {
                "Ticket": case,
                "Event": {"properties": {"at": {"type": "string", "nullable": True}}},
            },
            "parameters": {
                "Record": param("ticket_id", "integer", "path", required=True)
            },
            "headers": {"Rate": {"schema": {"type": "number"}}},
            "responses": {
                "Ok": content(
                    reference("Ticket"),
                    headers={"Remaining": reference("Rate", "headers")},
                )
            },
            "requestBodies": {
                "Change": {
                    "required": True,
                    "content": {
                        "multipart/form-data": {
                            "schema": {"type": "string", "format": "binary"}
                        },
                        "application/json": {
                            "schema": reference("Ticket"),
                            "examples": {"REMOVE-ME": "REMOVE-ME"},
                        },
                    },
                }
            },
            "securitySchemes": {
                "REMOVE-ME": {"type": "apiKey", "in": "header", "name": "REMOVE-ME"}
            },
            "pathItems": {"Update": path_item},
        },
        "paths": {"/cases/{ticket_id}": reference("Update", "pathItems")},
    }


def by_path(fields):
    return {f["path"]: f for f in fields}


def test_operations_resolve_local_components_override_parameters_and_never_return_values():
    doc = document()
    snapshot = deepcopy(doc)
    result = parse_openapi(doc)
    assert doc == snapshot and "REMOVE-ME" not in json.dumps(result)
    assert result["gaps"] == []
    assert [s["name"] for s in result["objects"]] == ["Event", "Ticket"]
    assert {"$.note", "$.id"} <= by_path(result["objects"][1]["fields"]).keys()
    update, delete = result["operations"]
    assert update["gaps"] == [] and delete["gaps"] == []
    assert update["method"] == "POST" and update["operation_id"] == "updateTicket"
    assert delete["method"] == "DELETE" and delete["operation_id"] == ""
    assert delete["responses"] == [
        {"status": "204", "name": "", "media": "", "fields": []}
    ]
    params = by_path(update["parameters"])
    assert set(params) == {
        "query.limit",
        "cookie.session",
        "header.X-Trace",
        "path.ticket_id",
    }
    assert (
        params["path.ticket_id"]["required"] and not params["query.limit"]["required"]
    )
    assert params["query.limit"]["type"] == "integer"
    assert by_path(delete["parameters"])["query.limit"]["type"] == "string"
    payload, binary = update["request"]
    assert payload["name"] == "Ticket" and payload["media"] == "application/json"
    assert payload["status"] == ""
    assert binary["fields"][0]["format"] == "binary"
    inputs = by_path(payload["fields"])
    assert "$.id" not in inputs and inputs["$.note"]["required"]
    assert inputs["$"]["required"]
    assert inputs["$.events[]"]["ref"] == "Event"
    assert inputs["$.events[].at"]["nullable"]
    assert inputs["$.meta.*"]["type"] == "number"
    assert (
        inputs["$.status"]["type"] == "integer|string"
        and inputs["$.status"]["nullable"]
    )
    assert inputs['$["start.date"]']["format"] == "date-time"
    assert [s["status"] for s in update["responses"]] == ["200", "4XX", "default"]
    success = by_path(update["responses"][0]["fields"])
    assert "$.note" not in success
    assert success["$.id"] == {
        "path": "$.id",
        "type": "integer",
        "format": "int64",
        "ref": "",
        "nullable": False,
        "required": True,
    }
    assert success["header.Remaining"]["type"] == "number"
    assert "$.错误类型" in by_path(update["responses"][1]["fields"])


def test_member_order_and_sample_changes_have_no_effect_on_projection():
    doc = document()
    original = parse_openapi(doc)

    def reverse(data):
        if isinstance(data, dict):
            return {k: reverse(v) for k, v in reversed(data.items())}
        if isinstance(data, list):
            return [reverse(v) for v in reversed(data)]
        return data

    reordered = reverse(doc)
    obj = reordered["components"]["schemas"]["Ticket"]
    obj["properties"]["subject"].update(example="new", enum=["new"], description="new")
    assert parse_openapi(reordered) == original


def test_all_http_methods_are_descriptions_only():
    names = ["get", "post", "put", "patch", "delete", "head", "options", "trace"]
    methods = {key: {"responses": {"204": {"description": "no body"}}} for key in names}
    doc = {"openapi": "3.0.3", "paths": {"/records": methods}}
    result = parse_openapi(doc)
    assert [op["method"] for op in result["operations"]] == [m.upper() for m in names]
    assert all(not op["gaps"] for op in result["operations"]) and not result["gaps"]


def test_combined_types_recursive_edge_and_media_parameters():
    doc = {
        "openapi": "3.1.1",
        "components": {
            "schemas": {
                "Node": {
                    "properties": {
                        "children": {"type": "array", "items": reference("Node")}
                    }
                },
                "Alias": reference("Node"),
            }
        },
        "paths": {
            "/": {
                "get": {
                    "parameters": [
                        content({"type": "integer"}, name="offset", **{"in": "query"})
                    ],
                    "responses": {
                        "200": content(
                            {
                                "allOf": [
                                    reference("Alias"),
                                    {
                                        "properties": {
                                            "Choice": {
                                                "oneOf": [
                                                    {"type": "string"},
                                                    {"type": "null"},
                                                ]
                                            },
                                            "Either": {
                                                "anyOf": [
                                                    {"type": "integer"},
                                                    {"type": "number"},
                                                ]
                                            },
                                            "Tuple": {
                                                "prefixItems": [
                                                    {"type": "string"},
                                                    {"type": "boolean"},
                                                ]
                                            },
                                        }
                                    },
                                ],
                            }
                        )
                    },
                }
            }
        },
    }
    result = parse_openapi(doc)
    op = result["operations"][0]
    assert not result["gaps"] and not op["gaps"]
    assert op["parameters"][0]["type"] == "integer"
    fields = by_path(op["responses"][0]["fields"])
    assert fields["$.allOf[0]"]["ref"] == "Alias"
    assert fields["$.allOf[0].children[]"]["ref"] == "Node"
    assert fields["$.allOf[1].Choice"]["nullable"]
    assert fields["$.allOf[1].Choice.oneOf[1]"]["type"] == "null"
    assert fields["$.allOf[1].Either.anyOf[1]"]["type"] == "number"
    assert fields["$.allOf[1].Tuple.prefixItems[0]"]["type"] == "string"
    assert len(fields) < 20


@pytest.mark.parametrize(
    "bad",
    [
        {"$ref": "https://REMOVE-ME.invalid/schemas.json"},
        {"$ref": "file:///REMOVE-ME"},
        {"$ref": "#/components/schemas/REMOVE-ME/properties/field"},
        {"$ref": "#/components/parameters/REMOVE-ME"},
        reference("REMOVE-ME"),
        {"type": "array"},
        {"oneOf": []},
        {"type": "object", "not": {"type": "string"}},
        {"type": ["string", {}]},
        {"type": "string", "format": "https://REMOVE-ME.invalid"},
        {"type": "object", "required": ["missing"]},
        {
            "type": "object",
            "properties": {"REMOVE-ME@example.invalid": {"type": "string"}},
        },
    ],
)
def test_unknowns_and_invalid_refs_always_report_gaps_without_echo(bad):
    doc = {
        "openapi": "3.0.0",
        "paths": {"/orders": {"get": {"responses": {"200": content(bad)}}}},
    }
    result = parse_openapi(doc)
    assert result["operations"][0]["gaps"]
    assert "REMOVE-ME" not in json.dumps(result)


def test_broken_paths_and_invalid_aliases_cannot_claim_coverage():
    result = parse_openapi(
        {
            "openapi": "3.1.0",
            "webhooks": {"unused": {}},
            "components": {"schemas": {"A": reference("B"), "B": reference("A")}},
            "paths": {
                "/hidden?key=REMOVE-ME": {"get": {}},
                "/orders/{id}": {"get": {"responses": {"200": {}}}, "post": None},
                "/empty": {"description": "none"},
                "/other": {"unsupported": {}},
            },
        }
    )
    assert "REMOVE-ME" not in str(result)
    assert len(result["operations"]) == 2
    assert all(op["gaps"] for op in result["operations"])
    assert "循环" in str(result["gaps"])
    assert "path.id" in by_path(result["operations"][0]["parameters"])
    assert parse_openapi({"openapi": "3.1.0", "paths": {}})["gaps"]


@pytest.mark.parametrize(
    "doc",
    [
        None,
        {},
        {"swagger": "2.0"},
        {"openapi": "3.1.0", "paths": []},
        {"openapi": "3.1.0", "components": {"schemas": "malformed"}},
    ],
)
def test_unsupported_document_raises_fixed_error(doc):
    with pytest.raises(ValueError):
        parse_openapi(doc)


def test_component_method_field_and_depth_limits():
    def parts(schemas):
        return {"openapi": "3.1.0", "components": {"schemas": schemas}}

    op = {"get": {"responses": {"204": {}}}}
    assert (
        len(
            parse_openapi(
                {"openapi": "3.0.3", "paths": {f"/p{i}": op for i in range(512)}}
            )["operations"]
        )
        == 512
    )
    deep = {"type": "string"}
    for _ in range(20):
        deep = {"type": "array", "items": deep}
    for doc in (
        {"openapi": "3.0.3", "paths": {f"/p{i}": op for i in range(513)}},
        parts({f"X{i}": {"type": "object"} for i in range(513)}),
        parts(
            {"X": {"properties": {f"p{i}": {"type": "number"} for i in range(12000)}}}
        ),
        parts({"X": deep}),
        parts({f"A{i}": reference(f"A{i + 1}") for i in range(21)}),
    ):
        with pytest.raises(ValueError, match="上限"):
            parse_openapi(doc)


def test_page_mapping_only_from_selected_operation_across_local_path_item_refs():
    doc = document()
    target = "/cases/{ticket_id}"
    item = doc["components"]["pathItems"]["Update"]
    item["post"]["x-fdg-pages"] = ["/after-login", "/cases/{id}"]
    assert page_links(doc, target, "POST") == ["/after-login", "/cases/{id}"]
    assert page_links(doc, target, "delete") == []
    assert page_links(doc, target, "PATCH") is None
    doc["paths"][target] = item
    assert page_links(doc, target, "post") == ["/after-login", "/cases/{id}"]
    item["post"]["x-fdg-pages"] = [{"path": "/malformed"}]
    assert page_links(doc, target, "POST") is None
    doc["paths"][target] = {"$ref": "https://REMOVE-ME.invalid/pathItems.json"}
    assert page_links(doc, target, "POST") is None
    doc["paths"] = None
    assert page_links(doc, target, "POST") is None


def test_incomplete_declarations_stay_local_to_their_operation():
    """Errors must not leak untrusted values or erase a well-formed neighbor."""
    doc = {
        "openapi": "3.1.0",
        "components": {
            "schemas": {
                "REMOVE-ME@invalid": {},
                "Broken": {
                    "properties": [],
                    "required": 1,
                    "additionalProperties": "REMOVE-ME",
                },
            }
        },
        "paths": {
            "x-ignore": {"post": {}},
            "/records/123456789012": {"post": {}},
            "/cases": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json; charset=utf-8": {
                                    "schema": {"type": "integer"}
                                }
                            }
                        }
                    }
                },
                "put": {
                    "parameters": [
                        {},
                        param("id", where="path"),
                        param("page"),
                        param("page"),
                        {"name": "multi", "in": "query", "content": {}},
                    ],
                    "requestBody": {"content": []},
                    "responses": {
                        "200": {"headers": [], "content": {"bad/REMOVE-ME?secret": {}}}
                    },
                },
                "patch": {
                    "operationId": "bad@REMOVE-ME",
                    "parameters": False,
                    "responses": {"x-ignore": {}, "REMOVE-ME": {}},
                    "callbacks": {"REMOVE-ME": {}},
                },
                "post": {"responses": {"204": {"headers": {"bad@REMOVE-ME": {}}}}},
            },
        },
    }
    projected = parse_openapi(doc)
    assert "REMOVE-ME" not in str(projected)
    assert projected["gaps"]
    ops = {op["method"]: op for op in projected["operations"]}
    assert set(ops) == {"GET", "PUT", "PATCH", "POST"}
    assert not ops["GET"]["gaps"]
    assert all(ops[k]["gaps"] for k in ["PUT", "PATCH", "POST"])


def test_conflicting_path_reference_and_invalid_parameter_fanout():
    doc = document()
    doc["paths"]["/cases/{ticket_id}"]["put"] = {"responses": {"204": {}}}
    assert parse_openapi(doc)["gaps"]
    with pytest.raises(ValueError, match="上限"):
        parse_openapi(
            {
                "openapi": "3.1.0",
                "paths": {"/": {"get": {"parameters": [None] * 100001}}},
            }
        )
