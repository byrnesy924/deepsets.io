import json

from src.chat.agents import conversation
from src.chat.core import OffTopicStanding
from tests.chat_helpers import make_turn


def test_the_off_topic_warning_is_tagged_data_on_the_question():
    standing = OffTopicStanding(strikes=1, limit=3, hours=24)
    [message] = conversation(make_turn("What's the capital of France?"), off_topic=standing)
    question, _, tag = message["content"].partition("\n\n<off_topic_warning>\n")
    assert question == "What's the capital of France?"
    assert json.loads(tag.removesuffix("\n</off_topic_warning>")) == {
        "off_topic_questions_left": 1,
        "lockout_hours": 24,
    }


def test_no_warning_without_a_standing():
    [message] = conversation(make_turn("hi"))
    assert message["content"] == "hi"
