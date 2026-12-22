from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .config import Host, PoppyConfig, without_default_port

if TYPE_CHECKING:
    from fastapi import APIRouter

_POPPY = "/.well-known/poppy.json"
_OAUTH = "/.well-known/oauth-protected-resource"
_JSON = "application/json; charset=utf-8"
_LOG = logging.getLogger(__name__)
_HOSTS: TypeAdapter[frozenset[Host]] = TypeAdapter(frozenset[Host])


def _allowed_hosts(config: PoppyConfig) -> frozenset[str]:
    enabled = config.enabled
    if (override := os.getenv("POPPY_ENABLED")) is not None:
        override = override.lower()
        if override not in ("true", "false"):
            _LOG.warning(
                "Invalid POPPY_ENABLED: expected true or false; discovery disabled"
            )
            return frozenset()
        enabled = override == "true"
    if not enabled:
        return frozenset()
    if (hosts := os.getenv("POPPY_HOSTS")) is not None:
        try:
            return _HOSTS.validate_json(hosts)
        except ValidationError:
            _LOG.warning(
                "Invalid POPPY_HOSTS: expected a JSON array of exact hosts; discovery disabled"
            )
            return frozenset()
    return frozenset(
        config.hosts if config.hosts is not None else (config.organization.domain,)
    )


def _route_path(scope: Scope) -> str:
    path: str = scope["path"]
    root: str = scope.get("root_path", "")
    return path[len(root) :] if root and path.startswith(root + "/") else path


def _check_config(config: object) -> None:
    if not isinstance(config, PoppyConfig):
        raise TypeError(
            "Expected PoppyConfig; use PoppyConfig.model_validate(settings) for a dictionary"
        )


class _Discovery:
    def __init__(self, config: PoppyConfig) -> None:
        _check_config(config)
        self.paths = (_POPPY, _OAUTH) if config.manage_oauth_route else (_POPPY,)
        self.headers = {
            "Cache-Control": config.cache_control,
            "Vary": "Host",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff",
        }
        poppy = config.model_dump(
            include={"organization", "apis", "protocol_version"}, exclude_none=True
        )
        poppy["web"] = config.web.model_dump(
            include={"disabled", "unscoped", "browser_session_endpoint"},
            exclude_defaults=True,
        )
        organization = poppy.pop("organization")
        oauth = config.oauth
        if oauth:
            poppy["auth"] = oauth.model_dump(
                include={"issuer", "disabled", "scopes", "scope_hints"},
                exclude_defaults=True,
            )
        self.documents: dict[tuple[str, str], dict[str, Any]] = {}
        for domain in _allowed_hosts(config):
            self.documents[_POPPY, domain] = {
                **poppy,
                "organization": {**organization, "domain": domain},
            }
            if oauth and config.manage_oauth_route:
                metadata: dict[str, Any] = {
                    "resource": f"https://{domain}",
                    "authorization_servers": [oauth.issuer],
                }
                if oauth.scopes_supported:
                    metadata["scopes_supported"] = oauth.scopes_supported
                self.documents[_OAUTH, domain] = metadata

    def respond(self, path: str, scope: Scope) -> JSONResponse:
        hosts = [v for k, v in scope["headers"] if k.lower() == b"host"]
        domain = (
            without_default_port(hosts[0].lower().decode("latin-1"))
            if len(hosts) == 1
            else ""
        )
        body = self.documents.get((path, domain))
        if body is None:
            return JSONResponse(
                {"detail": "Not Found"},
                404,
                {"Cache-Control": "no-store"},
                media_type=_JSON,
            )
        return JSONResponse(body, media_type=_JSON, headers=self.headers)


class PoppyMiddleware:
    """Pure ASGI discovery ahead of routing, including catch-all static mounts."""

    def __init__(self, app: ASGIApp, config: PoppyConfig) -> None:
        self.app = app
        self._discovery = _Discovery(config)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in ("GET", "HEAD"):
            path = _route_path(scope)
            if path in self._discovery.paths:
                await self._discovery.respond(path, scope)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def install_poppy(app: Starlette, config: PoppyConfig) -> None:
    """Install before startup. Add middleware that should wrap discovery afterwards."""
    _check_config(config)
    app.add_middleware(PoppyMiddleware, config=config)


def poppy_router(config: PoppyConfig) -> APIRouter:
    """FastAPI router alternative. Include at the origin root before any catch-all routes."""
    try:
        from fastapi import APIRouter
    except ModuleNotFoundError as exc:
        if exc.name != "fastapi":
            raise
        raise ImportError(
            'Install the router with pip install "fastapi-poppy[fastapi]"'
        ) from exc

    router = APIRouter(include_in_schema=False)
    discovery = _Discovery(config)

    async def endpoint(request: Request) -> JSONResponse:
        return discovery.respond(_route_path(request.scope), request.scope)

    for path in discovery.paths:
        router.add_api_route(path, endpoint, methods=["GET", "HEAD"])
    return router
