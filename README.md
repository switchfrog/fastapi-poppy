# fastapi-poppy

ASGI middleware and FastAPI router for [Personal Agent Protocol (Poppy 1.0)](https://personalagentprotocol.org/docs/1.0/spec.md) discovery in FastAPI and Starlette. Serves `/.well-known/poppy.json` and `/.well-known/oauth-protected-resource` for optional [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728) OAuth metadata on Python 3.10+ with Pydantic v2.

Serving a static `poppy.json` file breaks down as soon as staging or preview hosts answer with your production domain, or a catch-all SPA mount returns `200 text/html` on `/.well-known/oauth-protected-resource` where agents expect a JSON `404`. `fastapi-poppy` checks the incoming `Host` header per request and serves validated JSON for both routes.

## Install

```sh
pip install "fastapi-poppy[fastapi]" uvicorn
```

The core `fastapi-poppy` package only depends on Starlette and Pydantic v2, so pure Starlette projects can run `pip install fastapi-poppy` without the `[fastapi]` extra.

## Quick start

```python
# main.py
from fastapi import FastAPI
from fastapi_poppy import Organization, PoppyConfig, install_poppy

app = FastAPI()

config = PoppyConfig(
    organization=Organization(name="Shop", domain="example.com"),
)
install_poppy(app, config)
```

If your app already serves `/.well-known/oauth-protected-resource`, set `manage_oauth_route=False` on `PoppyConfig` so `install_poppy` only intercepts `/.well-known/poppy.json`.

Start Uvicorn and pass a matching `Host` header to `curl`:

```sh
uvicorn main:app --host 127.0.0.1 --port 8000
```

```sh
curl -H 'Host: example.com' http://127.0.0.1:8000/.well-known/poppy.json
```

```json
{
  "protocol_version": "1.0",
  "organization": { "name": "Shop", "domain": "example.com" },
  "web": {}
}
```

`web: {}` advertises signed-out web browsing. Without `oauth` configured, `GET /.well-known/oauth-protected-resource` returns HTTP `404` JSON (`{"detail": "Not Found"}`) with `Cache-Control: no-store`.

If you want to open the endpoint directly in a browser during local dev, run `POPPY_HOSTS='["127.0.0.1:8000"]' uvicorn main:app --host 127.0.0.1 --port 8000`. Poppy requires a dotted domain or IPv4 address, so `localhost` is rejected.

To exercise host isolation, `HEAD` parity, and `404` headers against your running Uvicorn server (Node.js 22.18+), run [`poppy-conformance`](https://github.com/switchfrog/poppy-conformance):

```sh
npx poppy-conformance --url http://127.0.0.1:8000 --host example.com
```

## Configuration

`PoppyConfig` and its nested types are frozen, strict Pydantic v2 models validated at construction. Use tuples for sequence fields in typed Python code, or load plain `dict`/`list` settings with `PoppyConfig.model_validate(raw_dict)`:

```python
# Model signatures exported by fastapi_poppy (strict, frozen Pydantic v2):
from typing import Literal
from pydantic import BaseModel

class Organization(BaseModel):
    name: str
    domain: str                      # e.g. "example.com" or "shop.example.com:8443" (omit :443)
    logo_uri: str | None = None      # https:// URL

class Web(BaseModel):
    disabled: bool = False           # API-only; requires at least one entry in apis
    unscoped: bool = False           # browser sign-in grants full account access
    browser_session_endpoint: str | None = None  # https:// base URL without trailing slash, query, or fragment

class API(BaseModel):
    type: Literal["openapi", "mcp"]
    url: str                         # https:// URL
    description: str

class ScopeHint(BaseModel):
    changes: Literal["none", "reversible", "irreversible"]
    personal_data: bool

class OAuth(BaseModel):
    issuer: str                      # https:// issuer identifier without query or fragment
    disabled: bool = False
    scopes_supported: tuple[str, ...] | None = None  # emitted in /.well-known/oauth-protected-resource
    scopes: dict[str, str] | None = None             # emitted under auth.scopes in /.well-known/poppy.json
    scope_hints: dict[str, ScopeHint] | None = None  # emitted under auth.scope_hints in /.well-known/poppy.json

class PoppyConfig(BaseModel):
    organization: Organization
    protocol_version: Literal["1.0"] = "1.0"
    hosts: tuple[str, ...] | None = None        # defaults to (organization.domain,); () denies all hosts
    enabled: bool = True                        # False returns non-cacheable JSON 404s
    manage_oauth_route: bool = True             # False leaves /.well-known/oauth-protected-resource to your app
    cache_control: str = "public, max-age=3600" # sent on 200 GET/HEAD; 404s always send "no-store"
    web: Web = Web()
    apis: tuple[API, ...] | None = None
    oauth: OAuth | None = None
```

`fastapi-poppy` covers `web`, `apis`, and single-issuer `oauth` discovery at the origin root; it does not generate `agent`, `tasks`, `extensions`, `supported_versions`, or multi-server RFC 9728 documents.

## Advertising APIs and OAuth

```python
# main.py
from fastapi import FastAPI
from fastapi_poppy import API, OAuth, Organization, PoppyConfig, ScopeHint, Web, install_poppy

app = FastAPI()

config = PoppyConfig(
    organization=Organization(
        name="Shop",
        domain="example.com",
        logo_uri="https://example.com/logo.png",
    ),
    web=Web(browser_session_endpoint="https://example.com/poppy/browser-session"),
    apis=(
        API(
            type="openapi",
            url="https://example.com/openapi.json",
            description="Orders and returns",
        ),
        API(
            type="mcp",
            url="https://api.example.com/mcp",
            description="Product search",
        ),
    ),
    oauth=OAuth(
        issuer="https://auth.example.com",
        scopes_supported=("catalog:search", "poppy:browser-sign-in"),
        scopes={
            "catalog:search": "Search products via MCP",
            "poppy:browser-sign-in": "Browse signed in with the permissions you approve",
        },
        scope_hints={
            "catalog:search": ScopeHint(changes="none", personal_data=False),
        },
    ),
)
install_poppy(app, config)
```

With `oauth` configured, the two endpoints emit:

```jsonc
// GET /.well-known/oauth-protected-resource -> 200
{
  "resource": "https://example.com",
  "authorization_servers": ["https://auth.example.com"],
  "scopes_supported": ["catalog:search", "poppy:browser-sign-in"]
}

// GET /.well-known/poppy.json -> 200
{
  "protocol_version": "1.0",
  "organization": {
    "name": "Shop",
    "domain": "example.com",
    "logo_uri": "https://example.com/logo.png"
  },
  "web": {
    "browser_session_endpoint": "https://example.com/poppy/browser-session"
  },
  // ...apis, plus:
  "auth": {
    "issuer": "https://auth.example.com",
    "scopes": {
      "catalog:search": "Search products via MCP",
      "poppy:browser-sign-in": "Browse signed in with the permissions you approve"
    },
    "scope_hints": {
      "catalog:search": { "changes": "none", "personal_data": false }
    }
  }
}
```

`scopes_supported` lists the OAuth scope tokens published in RFC 9728 metadata (leave it `None` or empty if agents should read supported scopes from your OAuth issuer's own server metadata), whereas `scopes` and `scope_hints` add human-readable descriptions and side-effect hints to `poppy.json`.

Setting `OAuth(..., disabled=True)` keeps `200` issuer discovery active on both routes and adds `"disabled": true` under `auth` in `poppy.json`, which is useful when pausing agent sign-in without breaking RFC 9728 metadata for other clients.

Keep `Web.browser_session_endpoint` free of a trailing slash: `PoppyConfig` rejects query strings and fragments at construction, and agents construct the authorization URL by appending `/authorize` directly to the base string.

## Middleware ordering and `APIRouter`

`install_poppy(app, config)` works on both `FastAPI` and `Starlette` instances. It registers `PoppyMiddleware`, which intercepts `GET` and `HEAD` on the managed `.well-known` paths ahead of URL routing (so it still takes precedence over a catch-all `StaticFiles(html=True)` mounted at `"/"`) and adds nothing to your OpenAPI schema. If you are wrapping a raw ASGI callable directly, instantiate `asgi_app = PoppyMiddleware(app, config=config)`.

Because Starlette executes middleware in last-added-runs-first order:

- Call `install_poppy` after `TrustedHostMiddleware` or blanket auth/locale middleware if discovery should return its own JSON `404` instead of their `400` or redirect.
- Add `CORSMiddleware` or security-header middleware after `install_poppy` if those headers should wrap discovery responses too.

If you want discovery to run inside FastAPI's router and middleware stack instead, mount `poppy_router(config)` at the root before any catch-all mount, in place of `install_poppy`:

```python
# main.py
from fastapi import FastAPI
from fastapi_poppy import Organization, PoppyConfig, poppy_router

app = FastAPI()
config = PoppyConfig(
    organization=Organization(name="Shop", domain="example.com"),
)
app.include_router(poppy_router(config))
```

`poppy_router` uses standard FastAPI routing, including `405` on other HTTP methods and `307` trailing-slash redirects.

## Multi-host deployments and environment overrides

When one deployment serves multiple domains, list all of them in `hosts=("shop.example.com", "shop.example.co.uk")`. Each response sets `organization.domain` and the OAuth `resource` to whichever host matched. Make sure your reverse proxy preserves the original `Host` header; `X-Forwarded-Host` is ignored.

You can also override `hosts` and `enabled` via environment variables:

```sh
export POPPY_HOSTS='["shop.example.com","shop.example.co.uk"]'

# or disable discovery on a staging deployment:
export POPPY_ENABLED=false
```

`POPPY_HOSTS` expects a JSON array of hostnames, and `POPPY_ENABLED` accepts `true` or `false` (case-insensitive). Malformed values log a startup warning and disable discovery so all requests return `404` JSON.

### Subpaths and CDN caching

Agents always fetch `/.well-known/...` at the public origin root. When running behind a proxy prefix or Uvicorn `--root-path`, forward root `/.well-known/poppy.json` and `/.well-known/oauth-protected-resource` internally to the app rather than redirecting.

`200` responses include `Vary: Host` and default to `Cache-Control: public, max-age=3600`. Key any shared CDN cache by `Host` (including port) plus path, and purge cached responses when changing domains or disabling discovery.

## Links

- [`poppy-conformance`](https://github.com/switchfrog/poppy-conformance) — HTTP conformance runner and GitHub Action
- [Poppy Company validator](https://personalagentprotocol.org/kit/company)
- [MIT License](https://github.com/switchfrog/fastapi-poppy/blob/main/LICENSE)
