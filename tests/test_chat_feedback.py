from datetime import UTC, datetime

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from src.chat.app import create_app
from src.chat.feedback import DynamoFeedback, Feedback, parse_feedback
from src.chat.limits import DynamoLimits, LimitSettings
from src.chat.request import RequestError
from tests.chat_helpers import ScriptedCore, sample_graph

TABLE = "deepsets-chat"
SECRET = "test-secret"
BODY = {
    "conversationId": "c_1",
    "messageId": "m_1",
    "rating": "up",
    "question": "Who is Ben UFO?",
    "answer": "I don't know!",
}


@pytest.fixture
def dynamodb(monkeypatch):
    for name, value in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                        "AWS_DEFAULT_REGION": "eu-west-2"}.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-2")
        client.create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        yield client


def item(dynamodb, message_id="m_1"):
    return dynamodb.get_item(TableName=TABLE, Key={"pk": {"S": f"feedback#{message_id}"}})["Item"]


# --- validation ---------------------------------------------------------------------------


def test_parse_valid_feedback():
    assert parse_feedback(BODY | {"comment": "great"}) == Feedback(
        "c_1", "m_1", "up", "Who is Ben UFO?", "I don't know!", "great"
    )


@pytest.mark.parametrize(
    "change",
    [{"rating": "meh"}, {"messageId": ""}, {"question": None}, {"answer": 5}, {"comment": 7}],
)
def test_bad_feedback_is_bad_request(change):
    with pytest.raises(RequestError) as err:
        parse_feedback(BODY | change)
    assert err.value.status == 400


def test_a_long_comment_is_too_long():
    with pytest.raises(RequestError) as err:
        parse_feedback(BODY | {"comment": "x" * 501})
    assert (err.value.code, err.value.status) == ("too_long", 413)


# --- storage --------------------------------------------------------------------------------


def test_re_sending_replaces_the_rating(dynamodb):
    store = DynamoFeedback(TABLE, client=dynamodb, clock=lambda: datetime(2026, 12, 6, tzinfo=UTC))
    store.save(parse_feedback(BODY), "visitor")
    store.save(parse_feedback(BODY | {"rating": "down", "comment": "wrong"}), "visitor")
    saved = item(dynamodb)
    assert saved["rating"]["S"] == "down" and saved["comment"]["S"] == "wrong"
    assert saved["client"]["S"] == "visitor"  # the hashed visitor, not an IP
    assert int(saved["expires_at"]["N"]) > datetime(2027, 12, 1, tzinfo=UTC).timestamp()
    assert len(dynamodb.scan(TableName=TABLE)["Items"]) == 1  # one item per answer


# --- the endpoint -----------------------------------------------------------------------------


def app_client(dynamodb, **settings) -> TestClient:
    app = create_app(
        ScriptedCore(),
        None,
        origin_secret=SECRET,
        limits=DynamoLimits(TABLE, LimitSettings(**settings), client=dynamodb),
        feedback=DynamoFeedback(TABLE, client=dynamodb),
    )
    return TestClient(app)


def send(client, body=BODY, secret=SECRET):
    return client.post("/api/v1/chat/feedback", json=body, headers={"X-Origin-Secret": secret})


def test_endpoint_stores_and_answers_204(dynamodb):
    response = send(app_client(dynamodb))
    assert (response.status_code, response.content) == (204, b"")
    assert item(dynamodb)["rating"]["S"] == "up"


def test_endpoint_needs_the_worker_secret(dynamodb):
    assert send(app_client(dynamodb), secret="wrong").status_code == 403


def test_feedback_has_its_own_rate_limit(dynamodb):
    client = app_client(dynamodb, feedback_per_minute=2)
    statuses = [send(client, BODY | {"messageId": f"m_{i}"}).status_code for i in range(3)]
    assert statuses == [204, 204, 429]


def test_feedback_doesnt_use_up_questions(dynamodb):
    client = app_client(dynamodb, per_minute=1)
    send(client)
    graphs = type("G", (), {"get": staticmethod(sample_graph)})()
    chat = TestClient(
        create_app(
            ScriptedCore(),
            graphs,
            origin_secret=SECRET,
            limits=DynamoLimits(TABLE, LimitSettings(per_minute=1), client=dynamodb),
        )
    )
    body = {"clientRequestId": "r", "conversationId": None, "context": {},
            "messages": [{"role": "user", "content": "hi"}]}  # fmt: skip
    assert (
        chat.post("/api/v1/chat", json=body, headers={"X-Origin-Secret": SECRET}).status_code == 200
    )
