import asyncio
import os
import socket
import ssl
import subprocess
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.staticfiles import StaticFiles

from fastapi_poppy import (
    OAuth,
    Organization,
    PoppyConfig,
    PoppyMiddleware,
    install_poppy,
    poppy_router,
)

POPPY = "/.well-known/poppy.json"
OAUTH = "/.well-known/oauth-protected-resource"
ORG = Organization(name="Shop", domain="example.com")
ISSUER = "https://auth.example.com/tenant"


@pytest.fixture(autouse=True)
def clear_environment(monkeypatch):
    monkeypatch.delenv("POPPY_HOSTS", raising=False)
    monkeypatch.delenv("POPPY_ENABLED", raising=False)


def test_original_case_and_duplicate_asgi_headers():
    app = PoppyMiddleware(
        Starlette(), PoppyConfig(organization=ORG, oauth=OAuth(issuer=ISSUER))
    )

    async def status(path, headers):
        messages = []

        async def send(message):
            messages.append(message)

        scope = {"type": "http", "path": path, "method": "GET", "headers": headers}
        await app(scope, None, send)
        return messages[0]["status"]

    for path in (POPPY, OAUTH):
        assert asyncio.run(status(path, [(b"Host", b"example.com")])) == 200
        assert asyncio.run(status(path, [])) == 404
        assert (
            asyncio.run(
                status(path, [(b"host", b"example.com"), (b"Host", b"other.test")])
            )
            == 404
        )


def test_organization_subclass_does_not_publish_private_fields():
    class Shop(Organization):
        billing_email: str

    org = Shop(name="Shop", domain="example.com", billing_email="private@example.com")
    with serve(PoppyMiddleware(Starlette(), PoppyConfig(organization=org))) as client:
        result = check(client, POPPY, "example.com", 200)
        assert result.json()["organization"] == {
            "name": "Shop",
            "domain": "example.com",
        }


@contextmanager
def serve(app, *, cert=None, key=None, monkeypatch=None, root_path=""):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        scheme = "https" if cert else "http"
        host = f"127.0.0.1:{sock.getsockname()[1]}"
        origin = f"{scheme}://{host}"
        if monkeypatch:
            monkeypatch.setenv("POPPY_HOSTS", f'["{host}"]')
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                root_path=root_path,
                ssl_certfile=cert,
                ssl_keyfile=key,
                log_level="error",
                timeout_keep_alive=1,
            )
        )
        thread = Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            verify = ssl.create_default_context(cafile=cert) if cert else True
            with httpx.Client(
                base_url=origin, verify=verify, trust_env=False
            ) as client:
                yield client
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()


def shop(directory, config, *, router=False):
    app = FastAPI()
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["example.com", "EXAMPLE.COM", "127.0.0.1"]
    )

    @app.middleware("http")
    async def locale_and_auth(request, call_next):
        if request.scope["path"] == "/private":
            return PlainTextResponse("Sign in", 401)
        if request.scope["path"] == "/shop":
            return RedirectResponse("/en/shop")
        return await call_next(request)

    @app.get("/robots.txt")
    @app.get("/sitemap.xml")
    async def public_files():
        return PlainTextResponse("public")

    if router:
        app.include_router(poppy_router(config))
    (directory / ".well-known").mkdir(parents=True)
    (directory / "index.html").write_text("Shop SPA")
    (directory / POPPY.lstrip("/")).write_text("stale discovery")
    (directory / OAUTH.lstrip("/")).write_text("<html>stale fallback</html>")
    app.mount("/", StaticFiles(directory=directory, html=True))
    if not router:
        install_poppy(app, config)
    app.add_middleware(CORSMiddleware, allow_origins=["https://client.test"])

    @app.middleware("http")
    async def security(request, call_next):
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        return response

    return app


def check(client, path, host, status, **headers):
    request_headers = {"Host": host, **headers}
    get = client.get(path, headers=request_headers)
    head = client.head(path, headers=request_headers)
    assert get.status_code == head.status_code == status
    for name in ("content-type", "cache-control", "content-length"):
        assert head.headers[name] == get.headers[name]
    assert head.content == b""
    assert get.headers["content-type"] == "application/json; charset=utf-8"
    if status == 404:
        assert get.headers["cache-control"] == "no-store"
        assert get.json() == {"detail": "Not Found"}
    else:
        assert get.headers["x-content-type-options"] == "nosniff"
        assert "frame-ancestors 'none'" in get.headers["content-security-policy"]
    return get


@pytest.mark.parametrize("enabled", [True, False])
def test_uvicorn_root_path_never_falls_through_to_static(tmp_path, enabled):
    app = shop(tmp_path, PoppyConfig(organization=ORG, enabled=enabled))
    with serve(app, root_path="/shop") as client:
        check(client, POPPY, "example.com", 200 if enabled else 404)
        check(client, OAUTH, "example.com", 404)
        for path in (POPPY, OAUTH):
            check(client, path, "preview.example.com", 404)
        assert client.get("/").text == "Shop SPA"


@pytest.mark.parametrize("router", [False, True])
def test_compression_and_host_variation(router):
    app = FastAPI()
    config = PoppyConfig(
        organization=ORG,
        hosts=("example.com", "shop.test"),
        oauth=OAuth(issuer=ISSUER, scopes_supported=()),
    )
    if router:
        app.include_router(poppy_router(config))
    else:
        install_poppy(app, config)
    app.add_middleware(GZipMiddleware, minimum_size=1)
    app.add_middleware(CORSMiddleware, allow_origins=["https://client.test"])
    with serve(app, root_path="/shop") as client:
        for path in (POPPY, OAUTH):
            for host in config.hosts:
                headers = {
                    "Host": host,
                    "Origin": "https://client.test",
                    "Accept-Encoding": "gzip",
                }
                get = client.get(path, headers=headers)
                head = client.head(path, headers=headers)
                assert get.status_code == head.status_code == 200
                assert (
                    get.headers["content-encoding"]
                    == head.headers["content-encoding"]
                    == "gzip"
                )
                assert get.headers["content-length"] == head.headers["content-length"]
                assert head.content == b""
                for response in (get, head):
                    assert set(response.headers["vary"].lower().split(", ")) == {
                        "host",
                        "origin",
                        "accept-encoding",
                    }
                if path == OAUTH:
                    assert get.json() == {
                        "resource": f"https://{host}",
                        "authorization_servers": [ISSUER],
                    }
                else:
                    assert get.json()["organization"]["domain"] == host


def test_descriptions_and_hints_belong_only_in_auth():
    scopes = {
        "orders:read": "View your orders",
        "poppy:browser-sign-in": "Browse signed in",
    }
    oauth = OAuth(
        issuer=ISSUER,
        scopes=scopes,
        scopes_supported=tuple(scopes),
        scope_hints={"orders:read": {"changes": "none", "personal_data": True}},
    )
    app = PoppyMiddleware(Starlette(), PoppyConfig(organization=ORG, oauth=oauth))
    with serve(app) as client:
        assert check(client, POPPY, "example.com", 200).json()["auth"] == {
            "issuer": ISSUER,
            "scopes": scopes,
            "scope_hints": {"orders:read": {"changes": "none", "personal_data": True}},
        }
        assert check(client, OAUTH, "example.com", 200).json() == {
            "resource": "https://example.com",
            "authorization_servers": [ISSUER],
            "scopes_supported": list(scopes),
        }


@pytest.mark.parametrize("var", ["POPPY_ENABLED", "POPPY_HOSTS"])
def test_invalid_environment_warns_once_without_values(monkeypatch, caplog, var):
    monkeypatch.setenv(var, "private-mistake")
    app = PoppyMiddleware(Starlette(), PoppyConfig(organization=ORG))
    with serve(app) as client:
        for path in (POPPY, OAUTH):
            check(client, path, "example.com", 404)
    assert caplog.text.count(var) == 1
    assert "private-mistake" not in caplog.text


@pytest.mark.parametrize("router", [False, True])
def test_fastapi_companions_and_guest_discovery(tmp_path, router):
    app = shop(tmp_path, PoppyConfig(organization=ORG), router=router)
    with serve(app) as client:
        assert set(client.get("/openapi.json").json()["paths"]) == {
            "/robots.txt",
            "/sitemap.xml",
        }
        for path in ("/robots.txt", "/sitemap.xml"):
            assert client.get(path).text == "public"
        assert client.get("/private").status_code == 401
        assert client.get("/shop").headers["location"] == "/en/shop"
        assert client.get("/").text == "Shop SPA"
        assert client.get("/", headers={"Host": "unknown.test"}).status_code == 400
        for host in ("example.com", "example.com:443", "EXAMPLE.COM"):
            result = check(client, POPPY, host, 200, Origin="https://client.test")
            assert result.json() == {
                "protocol_version": "1.0",
                "organization": {"name": "Shop", "domain": "example.com"},
                "web": {},
            }
            assert result.headers["cache-control"] == "public, max-age=3600"
            assert (
                result.headers["access-control-allow-origin"] == "https://client.test"
            )
            assert result.headers["x-frame-options"] == "DENY"
            check(client, OAUTH, host, 404)


def test_host_isolation_and_oauth(tmp_path):
    config = PoppyConfig(
        organization=ORG,
        hosts=["EXAMPLE.COM", "example.com:8443"],
        oauth=OAuth(issuer=ISSUER, disabled=True, scopes_supported=("orders:read",)),
        web={"browser_session_endpoint": "https://example.com/join", "unscoped": True},
        apis=[
            {
                "type": "openapi",
                "url": "https://example.com/openapi.json",
                "description": "Shop",
            }
        ],
        cache_control="no-store",
    )
    with serve(shop(tmp_path, config)) as client:
        for host in (
            "www.example.com",
            "staging.example.com",
            "a.vercel.app",
            "a.pages.dev",
            "a.workers.dev",
            "a.netlify.app",
            "",
            "example.com.",
            "example.com:8443:443",
            "example.com:443:443",
            "example.com:bad",
            "example.com:8000",
            "x@example.com",
        ):
            for path in (POPPY, OAUTH):
                check(client, path, host, 404, **{"X-Forwarded-Host": "example.com"})
        for domain in ("example.com:8443", "example.com"):
            result = check(
                client, POPPY, domain, 200, **{"X-Forwarded-Host": "spoof.test"}
            )
            assert result.headers["cache-control"] == "no-store"
            assert result.json() == {
                "protocol_version": "1.0",
                "organization": {"name": "Shop", "domain": domain},
                "auth": {"issuer": ISSUER, "disabled": True},
                "apis": [
                    {
                        "type": "openapi",
                        "url": "https://example.com/openapi.json",
                        "description": "Shop",
                    }
                ],
                "web": {
                    "browser_session_endpoint": "https://example.com/join",
                    "unscoped": True,
                },
            }
            assert check(client, OAUTH, domain, 200).json() == {
                "resource": f"https://{domain}",
                "authorization_servers": [ISSUER],
                "scopes_supported": ["orders:read"],
            }


@pytest.mark.parametrize("router", [False, True])
def test_app_owns_oauth(router):
    app = FastAPI()
    config = PoppyConfig(
        organization=ORG, manage_oauth_route=False, oauth=OAuth(issuer=ISSUER)
    )
    if router:
        app.include_router(poppy_router(config))
    else:
        install_poppy(app, config)

    @app.get(OAUTH)
    async def existing_metadata():
        return {"owner": "app"}

    with serve(app) as client:
        assert client.get(OAUTH).json() == {"owner": "app"}
        assert check(client, POPPY, "example.com", 200).json()["auth"] == {
            "issuer": ISSUER
        }


@pytest.mark.parametrize(
    "enabled,hosts,status",
    [
        ("TRUE", '["shop.test"]', 200),
        ("false", '["shop.test"]', 404),
        ("invalid", '["shop.test"]', 404),
        ("true", '["shop.test","*"]', 404),
        ("true", "shop.test", 404),
        ("true", "[]", 404),
        ("true", "null", 404),
    ],
)
def test_starlette_environment(monkeypatch, enabled, hosts, status):
    monkeypatch.setenv("POPPY_HOSTS", hosts)
    monkeypatch.setenv("POPPY_ENABLED", enabled)
    app = PoppyMiddleware(
        Starlette(), PoppyConfig(organization=ORG, oauth=OAuth(issuer=ISSUER))
    )
    with serve(app) as client:
        for path in (POPPY, OAUTH):
            check(client, path, "example.com", 404)
            check(client, path, "shop.test", status)


def test_https(tmp_path, monkeypatch):
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            key,
            "-out",
            cert,
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
    )
    app = shop(tmp_path / "public", PoppyConfig(organization=ORG))
    with serve(app, cert=cert, key=key, monkeypatch=monkeypatch) as client:
        assert client.get(POPPY).status_code == 200
        assert client.get(OAUTH).status_code == 404
        if validator := os.getenv("POPPY_VALIDATOR"):
            subprocess.run(
                [
                    "node",
                    Path(validator).resolve(),
                    "check",
                    str(client.base_url),
                    "--milestone",
                    "foundation",
                    "--allow-private-addresses",
                ],
                check=True,
                cwd=tmp_path,
                env={**os.environ, "NODE_EXTRA_CA_CERTS": str(cert)},
            )
