from astrbot_plugin_link_guard.messages import sanitize_chain, sanitize_llm_response


class Plain:
    type = "Plain"

    def __init__(self, text: str):
        self.text = text


class Node:
    type = "Node"

    def __init__(self, content):
        self.content = content


class Chain:
    def __init__(self, *items):
        self.chain = list(items)


def test_sanitizes_plain_components_and_nested_nodes() -> None:
    top = Plain("请看 https://example.com")
    nested = Plain("备用：foo.example.org")
    chain = Chain(top, Node(Chain(nested)))

    assert sanitize_chain(chain) == 2
    assert top.text == "请看 hxxps://example[.]com"
    assert nested.text == "备用：foo[.]example[.]org"
    assert sanitize_chain(chain) == 0


def test_sanitizes_dictionary_message_components() -> None:
    chain = [{"type": "Plain", "data": {"text": "www.example.com"}}]
    assert sanitize_chain(chain) == 1
    assert chain[0]["data"]["text"] == "www[.]example[.]com"


def test_sanitizes_llm_completion_and_result_chain() -> None:
    class Response:
        completion_text = "https://example.com"
        result_chain = Chain(Plain("example.org"))

    response = Response()
    assert sanitize_llm_response(response) == 2
    assert response.completion_text == "hxxps://example[.]com"
    assert response.result_chain.chain[0].text == "example[.]org"
