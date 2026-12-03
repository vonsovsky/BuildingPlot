import httpx
import pytest

from plotfinder.http import PoliteClient


class FakeTime:
    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def test_waits_configured_delay_between_requests():
    ft = FakeTime()
    client = PoliteClient(
        60, "test", transport=httpx.MockTransport(lambda r: httpx.Response(200)), sleep=ft.sleep, clock=ft.clock
    )
    client.get("https://example.com/1")
    ft.t += 15  # some processing time
    client.get("https://example.com/2")
    assert ft.sleeps == [45]


def test_retries_on_503_then_succeeds():
    ft = FakeTime()
    responses = iter([httpx.Response(503), httpx.Response(200, json={"ok": True})])
    client = PoliteClient(
        1, "test", transport=httpx.MockTransport(lambda r: next(responses)), sleep=ft.sleep, clock=ft.clock
    )
    assert client.get("https://example.com").json() == {"ok": True}
    assert ft.sleeps[0] == 10  # backoff is at least 10 s


def test_does_not_retry_403():
    ft = FakeTime()
    client = PoliteClient(
        1, "test", transport=httpx.MockTransport(lambda r: httpx.Response(403)), sleep=ft.sleep, clock=ft.clock
    )
    with pytest.raises(httpx.HTTPStatusError):
        client.get("https://example.com")
    assert ft.sleeps == []
