# fastapi-poppy

Publish [Poppy 1.0](https://personalagentprotocol.org/docs/1.0/spec.md) discovery from FastAPI or Starlette.

```sh
pip install "fastapi-poppy[fastapi]" uvicorn
```

Save as `main.py` (Python 3.10+, Pydantic 2). **Already serving OAuth metadata?** Set `manage_oauth_route=False` in `PoppyConfig` or the installer will shadow your existing route, even without an issuer.

```python
from fastapi import FastAPI
from fastapi_poppy import Organization, PoppyConfig, install_poppy

app = FastAPI()
config = PoppyConfig(organization=Organization(name="Shop", domain="example.com"))
install_poppy(app, config)
```

Run `uvicorn main:app --host 127.0.0.1 --port 8000`. From a second terminal, set the Host header to match the configured domain (the local address alone returns 404):

```sh
curl -i -H 'Host: example.com' http://127.0.0.1:8000/.well-known/poppy.json
# 200 JSON: signed-out browsing (web: {})
curl -i -H 'Host: example.com' http://127.0.0.1:8000/.well-known/oauth-protected-resource
# 404 JSON: no issuer
```

Replace the example name and domain and deploy over **HTTPS**. Check the public origin with the [company validator](https://personalagentprotocol.org/kit/company). This package serves public metadata only. It doesn't detect agents, track visitors, implement sign-in or verify sessions.

## Options

`PoppyConfig` validates at construction. Use tuples in typed Python code for hosts, APIs and scope names. `PoppyConfig.model_validate(...)` also accepts settings dictionaries with lists. Unknown fields are rejected.

| Field | Default | Meaning |
| --- | --- | --- |
| `organization` | Required | `Organization(name=..., domain=..., logo_uri=...)`; HTTPS logo optional |
| `hosts` | Organization domain only | Exact hostnames, with non-default ports; empty list denies all |
| `enabled` | `True` | `False` returns non-cacheable 404s on managed routes |
| `manage_oauth_route` | `True` | Set `False` if the app already owns OAuth metadata |
| `protocol_version` | `"1.0"` | Only supported version |
| `web` | `Web()` | Signed-out browsing; optional browser join, `unscoped` or `disabled` |
| `apis` | Omitted | OpenAPI or MCP endpoints |
| `oauth` | Omitted | Existing issuer and optional scopes |
| `cache_control` | `"public, max-age=3600"` | Successful GET/HEAD responses only |

## Hosts and deployment

Preserve the original `Host` at your reverse proxy. `X-Forwarded-Host` is ignored. Hosts are case insensitive; omit `:443`, schemes, trailing dots, paths and wildcards. Only list domains you control. Each response names the matching host, including its non-default port. Without an issuer, different hosts mean different Companies.

`install_poppy` reads overrides when Starlette builds its middleware stack (typically at startup). Direct construction of `PoppyMiddleware` or `poppy_router` reads them immediately. Restart workers after changing them. To replace the allowlist:

```sh
export POPPY_HOSTS='["shop.example.com","shop.example.co.uk"]'
```

To turn off discovery instead:

```sh
export POPPY_ENABLED=false
```

Only `true` or `false` (case insensitive) and a JSON array of valid hosts are accepted. A malformed override disables discovery and logs a startup warning naming the variable, never the value. An empty array intentionally denies all hosts.

Serve both paths at the public origin root. With a proxy prefix or Uvicorn `--root-path`, forward those paths to the app internally. Exclude them from SPA rewrites, locale redirects, auth challenges, static exports and shared cache overrides. Responses vary by Host. Key CDN caches by host **and port** plus path, respect `no-store`, and purge on changes or shutdown. A cached response can outlive a kill switch.

## Framework choices

`install_poppy` adds pure ASGI middleware, so GET and HEAD take precedence over a catch-all `StaticFiles(html=True)` mount even when it was registered first. Other paths, methods, WebSockets and lifespan events pass through. No OpenAPI operations are added.

For Starlette alone, install `fastapi-poppy` without the extra. Use the same installer or replace the installation line with an ASGI wrapper (run `uvicorn main:asgi_app`):

```python
from fastapi_poppy import PoppyMiddleware

asgi_app = PoppyMiddleware(app, config=config)
```

Order matters. In FastAPI/Starlette the last middleware added runs first. Add Poppy **after** `TrustedHostMiddleware` and blanket login/locale middleware if discovery should return its own JSON 404 instead of their 400 or redirect. Add CORS and security headers **after** Poppy to cover discovery too. Outer middleware and the HTTP server can reject requests before they reach the package.

Alternatively, if discovery should run inside all application middleware, use the FastAPI router **instead of** the installer. Include it without a prefix, before any catch-all or static mount. `TrustedHostMiddleware` can reject uppercase hostnames before routing; allow the intended spellings there or use the installer for case-insensitive matching:

```python
from fastapi_poppy import poppy_router

app.include_router(poppy_router(config))
```

The router follows FastAPI routing rules, including possible 307 trailing-slash redirects and 405 method responses. Middleware intercepts only exact GET and HEAD paths.

## APIs and OAuth

Advertise only services you already provide. Replace the quickstart's `config` definition before installing:

```python
from fastapi_poppy import API, OAuth, ScopeHint, Web

config = PoppyConfig(
    organization=Organization(name="Shop", domain="example.com"),
    web=Web(browser_session_endpoint="https://example.com/poppy/browser-session"),
    apis=(
        API(
            type="openapi", url="https://example.com/openapi.json", description="Orders"
        ),
        API(
            type="mcp", url="https://api.example.com/mcp", description="Product search"
        ),
    ),
    oauth=OAuth(
        issuer="https://auth.example.com",
        scopes_supported=("orders:read", "poppy:browser-sign-in"),
        scopes={
            "orders:read": "View your orders and returns",
            "poppy:browser-sign-in": "Browse signed in with the other access you approve",
        },
        scope_hints={"orders:read": ScopeHint(changes="none", personal_data=True)},
    ),
)
```

- APIs must accept `Poppy-Session`. Use an API URL without a fragment. `Web(disabled=True)` requires at least one API and no browser join endpoint. `unscoped=True` requires a join endpoint and signals full account access. Use a join URL without a trailing slash: agents append `/authorize`.
- Browser join with sign-in requires the issuer to support `poppy:browser-sign-in`. Advertise it here or in issuer metadata. For unscoped access, explicitly describe full account access. `scopes` and `scope_hints` appear under `auth` in discovery, not in RFC 9728 metadata. Empty `scopes_supported` is omitted.
- `oauth` adds `auth.issuer` to discovery and publishes [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728) metadata with `resource` exactly `https://<host>`, `authorization_servers` containing the issuer and optional `scopes_supported`. The issuer must separately list each origin without a trailing slash in its `protected_resources`. Use `OAuth(..., disabled=True)` to retain issuer identity without offering sign-in.
- `manage_oauth_route=False` leaves that entire route, including security and cache policy, to your app. Ensure your metadata lists the same issuer. Never put secrets in discovery.

This package covers web, APIs and a single issuer at the origin root. It doesn't generate `agent`, `tasks`, `extensions`, `supported_versions`, path-specific MCP metadata or additional OAuth fields such as `resource_name` and `bearer_methods_supported`. Serve custom metadata yourself for multiple authorization servers.

## Troubleshooting

- **404 on discovery:** Check the actual `Host` and port, enabled flag and JSON syntax of `POPPY_HOSTS`. `localhost` isn't a dotted host; use `127.0.0.1:8000` if explicitly allowing local traffic.
- **404 only on OAuth:** Expected without an issuer. If you opted out, check your existing route. A 200 HTML fallback is not valid metadata.
- **429:** Inspect proxy, WAF and rate-limit middleware for both paths. A 429 doesn't establish that the site lacks an issuer.

[MIT License](https://github.com/switchfrog/fastapi-poppy/blob/main/LICENSE)
