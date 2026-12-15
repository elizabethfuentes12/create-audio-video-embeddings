"""Unit tests for the retrieval API: parameterized SQL, input validation and error handling.

No AWS calls are made: boto3 clients are replaced with mocks before the Lambda code is imported.
"""
import json
import os
import sys
from unittest import mock

import pytest

CODE = os.path.join(os.path.dirname(__file__), "..", "..", "lambdas", "code", "retrieval")
sys.path.insert(0, os.path.abspath(CODE))
os.environ.setdefault("AWS_DEFAULT_REGION", "us-west-2")

with mock.patch("boto3.client"), mock.patch("boto3.resource"):
    import aurora_service
    import lambda_function

INJECTION = "x' OR '1'='1'; DROP TABLE bedrock_integration.knowledge_bases; --"


def make_db():
    db = aurora_service.AuroraPostgres("cluster", "db", "secret")
    db.client = mock.Mock()
    db.client.execute_statement.return_value = {"formattedRecords": "[]", "ResponseMetadata": {}}
    return db


def sent(db):
    return db.client.execute_statement.call_args.kwargs


@pytest.mark.parametrize("how", ["cosine", "l2"])
def test_filter_values_are_bound_not_interpolated(how):
    db = make_db()
    db.similarity_search([0.1, 0.2], how=how, k=3, filter=[
        {"key": "source", "value": INJECTION}, {"key": "content_type", "value": INJECTION}])
    call = sent(db)
    assert "DROP" not in call["sql"] and "OR '1'" not in call["sql"]
    assert ":f0" in call["sql"] and ":f1" in call["sql"] and "LIMIT :k" in call["sql"]
    values = {p["name"]: p["value"] for p in call["parameters"]}
    assert values["f0"] == {"stringValue": INJECTION}
    assert values["k"] == {"longValue": 3}


def test_filter_key_must_be_allowlisted():
    with pytest.raises(ValueError):
        make_db().similarity_search([0.1], filter=[{"key": "id; DROP TABLE x", "value": "a"}])


@pytest.mark.parametrize("how", ["cosine; DROP TABLE x", "", None, "L2"])
def test_invalid_how_rejected(how):
    with pytest.raises(ValueError):
        make_db().similarity_search([0.1], how=how)


@pytest.mark.parametrize("k,expected", [(1000, 20), (0, 1), (-5, 1), ("7", 7)])
def test_k_is_clamped(k, expected):
    db = make_db()
    db.similarity_search([0.1], k=k)
    assert {p["name"]: p["value"] for p in sent(db)["parameters"]}["k"] == {"longValue": expected}


@pytest.mark.parametrize("k", ["1; DROP TABLE x", None, [1], {"a": 1}, float("inf")])
def test_k_garbage_rejected(k):
    with pytest.raises(ValueError):
        make_db().similarity_search([0.1], k=k)


def call_handler(body, raw=False):
    return lambda_function.lambda_handler({"body": body if raw else json.dumps(body)}, None)


@pytest.mark.parametrize("body", ["not json", "[1, 2]", "42"])
def test_bad_body_is_400(body):
    assert call_handler(body, raw=True)["statusCode"] == 400


@pytest.mark.parametrize("query", [123, "", "   ", {"a": 1}, "a" * 1001])
def test_bad_query_is_400(query):
    assert call_handler({"query": query})["statusCode"] == 400


def test_bad_how_is_400_via_handler():
    with mock.patch.object(lambda_function, "get_embeddings", create=True), \
         mock.patch("multimodal_retriever.get_embeddings", return_value=[0.1]):
        assert call_handler({"query": "q", "how": "x'; --"})["statusCode"] == 400


def test_500_does_not_leak_details():
    with mock.patch.object(lambda_function, "retrieve", side_effect=RuntimeError("secret-arn-123 boom")):
        resp = call_handler({"query": "hello"})
    assert resp["statusCode"] == 500
    assert "secret-arn-123" not in resp["body"] and "hello" not in resp["body"]


def test_invalid_method_is_400():
    assert call_handler({"method": "drop"})["statusCode"] == 400


@pytest.mark.parametrize("k", ["1;DROP TABLE x", None, [1], True, 1.5])
def test_bad_k_via_handler_is_clean_400(k):
    with mock.patch("multimodal_retriever.get_embeddings", return_value=[0.1]):
        resp = call_handler({"query": "q", "k": k})
    assert resp["statusCode"] == 400
    assert "pydantic" not in resp["body"] and "validation error" not in resp["body"]
