import pytest

from src.chat.request import RequestError, parse_turn


def body(**overrides):
    base = {
        "clientRequestId": "r1",
        "conversationId": None,
        "messages": [{"role": "user", "content": "Who is Ben UFO?"}],
        "context": {"graphVersion": "v", "selectedNode": "Ben UFO", "island": 3},
    }
    return base | overrides


def test_valid_first_turn_gets_new_ids():
    turn = parse_turn(body())
    assert turn.conversation_id.startswith("c_") and turn.message_id.startswith("m_")
    assert turn.question == "Who is Ben UFO?"
    assert turn.context.selected_node == "Ben UFO" and turn.context.island == 3


def test_later_turn_keeps_its_conversation_id():
    assert parse_turn(body(conversationId="c_abc")).conversation_id == "c_abc"


def test_context_fields_of_the_wrong_type_are_ignored_not_errors():
    turn = parse_turn(body(context={"island": "three", "selectedNode": 5, "filter": []}))
    assert (turn.context.island, turn.context.selected_node, turn.context.filter) == (
        None,
        None,
        None,
    )
    assert parse_turn(body(context=None)).context.graph_version is None


def test_island_true_is_not_an_island_number():
    assert parse_turn(body(context={"island": True})).context.island is None


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [{"role": "assistant", "content": "hi"}],
        [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}],
        [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}],
        [{"role": "user", "content": "   "}],
        [{"role": "user", "content": 5}],
        [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}] * 10
        + [{"role": "user", "content": "c"}],  # 21 messages
    ],
)
def test_bad_conversations_are_bad_request(messages):
    with pytest.raises(RequestError) as err:
        parse_turn(body(messages=messages))
    assert (err.value.code, err.value.status) == ("bad_request", 400)


def test_a_long_question_is_too_long():
    with pytest.raises(RequestError) as err:
        parse_turn(body(messages=[{"role": "user", "content": "x" * 2001}]))
    assert (err.value.code, err.value.status) == ("too_long", 413)


@pytest.mark.parametrize("bad", [None, "", "x" * 101, 7])
def test_client_request_id_is_required(bad):
    with pytest.raises(RequestError):
        parse_turn(body(clientRequestId=bad))


def test_not_an_object():
    with pytest.raises(RequestError):
        parse_turn(["not", "an", "object"])
