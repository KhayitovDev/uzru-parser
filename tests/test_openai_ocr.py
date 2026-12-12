"""The ready-made connector for OpenAI-compatible servers, against a local fake server."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from uzru_parser import OcrImage, OcrResult, openai_ocr

PNG = b"\x89PNG\r\n\x1a\nfake"


class Server:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.reply: dict[str, Any] = {}
        self.status = 200


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Server, str]]:
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1,localhost")
    state = Server()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - the http.server API
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.requests.append(
                {"path": self.path, "auth": self.headers["Authorization"], "body": body}
            )
            answer = json.dumps(state.reply).encode()
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args: object) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{httpd.server_port}/v1/"
    httpd.shutdown()


def reply(text: str, finish: str = "stop") -> dict[str, Any]:
    return {
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": finish}]
    }


def test_the_request_is_a_standard_chat_completion(server: tuple[Server, str]) -> None:
    state, url = server
    state.reply = reply("# Kirish\n\nMatn.")
    read = openai_ocr(url, "secret-key", "glm-ocr-uz", max_tokens=4096)
    result = read(OcrImage(PNG, page=1, width=1600, height=2263))
    assert result == OcrResult("# Kirish\n\nMatn.", truncated=False)
    request = state.requests[0]
    assert request["path"] == "/v1/chat/completions"
    assert request["auth"] == "Bearer secret-key"
    body = request["body"]
    assert body["model"] == "glm-ocr-uz" and body["temperature"] == 0
    assert body["max_tokens"] == 4096
    image, prompt = body["messages"][0]["content"]
    assert image["type"] == "image_url"
    assert image["image_url"]["url"] == "data:image/png;base64,iVBORw0KGgpmYWtl"
    assert prompt == {"type": "text", "text": "Text Recognition:"}


def test_a_length_stop_marks_the_answer_truncated(server: tuple[Server, str]) -> None:
    state, url = server
    state.reply = reply("| a | b |", finish="length")
    result = openai_ocr(url, "k", "m")(OcrImage(PNG, 1, 10, 10))
    assert result.truncated


def test_an_http_error_is_raised_as_it_is(server: tuple[Server, str]) -> None:
    import urllib.error

    state, url = server
    state.status = 503
    state.reply = {"error": "busy"}
    with pytest.raises(urllib.error.HTTPError):
        openai_ocr(url, "k", "m")(OcrImage(PNG, 1, 10, 10))
