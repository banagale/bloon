"""cloud setup warns before sending the API key over plain http to another host."""

import pytest

from bloon.cli.cloud import _is_plaintext_remote


@pytest.mark.parametrize(
    "url",
    ["http://valt.example.test", "http://192.0.2.10:8080", "HTTP://valt.example.test/api"],
)
def test_plain_http_to_another_host_is_flagged(url):
    assert _is_plaintext_remote(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://valt.example.test",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://[::1]:8080",
    ],
)
def test_https_and_loopback_are_not_flagged(url):
    assert not _is_plaintext_remote(url)
