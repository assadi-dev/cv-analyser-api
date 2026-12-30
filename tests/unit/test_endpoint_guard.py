"""Addresses typed by users for their own AI service: which ones are let through."""

import httpx
import pytest

from app.core.config import settings
from app.core.endpoint_guard import (
    EndpointRefusedError,
    PublicOnlyTransport,
    ensure_endpoint_allowed,
    guarded_transport,
    is_public_ip,
    normalize_custom_endpoint,
)


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")


def resolving_to(*addresses: str):
    async def resolver(host: str, port: int) -> list[str]:
        return list(addresses)

    return resolver


@pytest.mark.parametrize("ip", ["93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"])
def test_public_addresses(ip):
    assert is_public_ip(ip)


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "10.0.0.5", "172.16.0.1", "192.168.1.10", "169.254.169.254", "100.64.0.1",
    "0.0.0.0", "224.0.0.1", "::1", "::", "fe80::1", "fe80::1%en0", "fd00::1",
    "::ffff:127.0.0.1", "::ffff:169.254.169.254", "64:ff9b::7f00:1", "2002:7f00:1::", "nonsense",
])
def test_private_addresses_however_they_are_written(ip):
    assert not is_public_ip(ip)


def test_a_custom_endpoint_is_cleaned():
    assert normalize_custom_endpoint("  https://llm.example.com/v1/ ") == "https://llm.example.com/v1"


@pytest.mark.parametrize("url", [
    "", "llm.example.com/v1", "ftp://llm.example.com", "http://llm.example.com/v1",
    "http://localhost.example.com", "https://", "https://user:pass@llm.example.com",
    "https://llm.example.com/v1?key=1", "https://llm.example.com/#a", "https://llm.example.com:x",
])
def test_custom_endpoints_refused_on_their_form(url):
    with pytest.raises(EndpointRefusedError):
        normalize_custom_endpoint(url)


def test_http_on_this_machine_is_for_development_only(monkeypatch):
    assert normalize_custom_endpoint("http://localhost:1234/v1") == "http://localhost:1234/v1"

    monkeypatch.setattr(settings, "environment", "production")
    with pytest.raises(EndpointRefusedError):
        normalize_custom_endpoint("http://localhost:1234/v1")


async def test_production_refuses_a_name_that_leads_to_a_private_address(production):
    with pytest.raises(EndpointRefusedError):
        await ensure_endpoint_allowed("https://llm.example.com", resolving_to("10.0.0.5"))
    # One private address among public ones is enough.
    with pytest.raises(EndpointRefusedError):
        await ensure_endpoint_allowed(
            "https://llm.example.com", resolving_to("93.184.215.14", "127.0.0.1")
        )


async def test_production_accepts_a_public_address(production):
    await ensure_endpoint_allowed("https://llm.example.com", resolving_to("93.184.215.14"))


async def test_development_does_not_look_addresses_up():
    async def resolver(host, port):
        raise AssertionError("should not be called")

    await ensure_endpoint_allowed("http://localhost:11434", resolver)
    assert guarded_transport() is None


async def test_an_unknown_name_is_refused(production):
    async def resolver(host, port):
        raise OSError("no such host")

    with pytest.raises(EndpointRefusedError):
        await ensure_endpoint_allowed("https://nope.example.com", resolver)


async def test_the_transport_connects_to_the_address_it_checked():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    transport = PublicOnlyTransport(httpx.MockTransport(handler), resolving_to("93.184.215.14"))
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.post("https://llm.example.com/v1/chat", json={"a": 1})

    assert response.json() == {"ok": True}
    assert seen[0].url.host == "93.184.215.14"
    assert seen[0].headers["host"] == "llm.example.com"
    assert seen[0].extensions["sni_hostname"] == "llm.example.com"


async def test_the_transport_refuses_a_name_that_changed_to_a_private_address():
    def handler(request):
        raise AssertionError("should not connect")

    transport = PublicOnlyTransport(httpx.MockTransport(handler), resolving_to("127.0.0.1"))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(EndpointRefusedError):
            await client.get("https://llm.example.com")


async def test_a_redirect_to_a_private_address_is_refused_too():
    async def resolver(host, port):
        return ["93.184.215.14"] if host == "llm.example.com" else ["169.254.169.254"]

    transport = PublicOnlyTransport(
        httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "http://meta.internal/"})),
        resolver,
    )
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as client:
        with pytest.raises(EndpointRefusedError):
            await client.get("https://llm.example.com")
