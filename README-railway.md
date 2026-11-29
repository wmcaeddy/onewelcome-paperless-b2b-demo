# OneWelcome B2B × Paperless-ngx (Railway.com All-in-One) — Reproduction Runbook

> Generic, anonymised write-up of the demo setup migrated to **Railway.com** as a single all-in-one container with **Read / Write** role-based access control. All tenant names, domains, IDs and secrets are placeholders.

Step-by-step record of how the OneWelcome (OIP) B2B demo with Paperless-ngx is built and deployed on **Railway.com** (1 service, 1 persistent volume, 1 HTTPS domain), so it can be reproduced or rebuilt later.

> **Masking:** secrets, tokens and passwords are replaced with `<…>` placeholders. Tenant-specific IDs are shown as placeholders; replace them with your own values in a new tenant.

---

## 0. Overview

**Goal:** External partner organizations managed in OneWelcome DMv2 automatically get their own isolated space in Paperless-ngx, with **Read-Only (`<Org>-Read`)** or **Read-Write (`<Org>-Write`)** permissions driven by the user's DMv2 access role.

| Component | Role |
|---|---|
| OneWelcome **DMv2** | Source of truth: organizations, users, memberships, and access roles (`Paperless-User` → `ReadWrite`, `Paperless-Read` → `Read`) |
| OneWelcome **Access** | OIDC server for the `Paperless-ngx` client; calls a *User Details Customization* hook at each login |
| **Tulip** login (IdP `<tulip-idp-id>`) | Authenticates the users (DMv2 users live here) |
| **All-in-One Railway Service (`paperless-webserver`)** | Single container derived from `ghcr.io/paperless-ngx/paperless-ngx:3.3.1` running:<br>• **Paperless-ngx v3.3.1** + built-in **SQLite** (`/usr/src/paperless/storage/data/db.sqlite3`)<br>• **Embedded Redis** (`127.0.0.1:6379`)<br>• **claims-hook** (`app.py`, `provision.py`, `autoshare.py` on `127.0.0.1:8080`)<br>• **ASGI wrapper** (`asgi_wrapper.py`) routing `/<HOOK_SECRET>` and `/claims-hook/health` on port `8000` to `127.0.0.1:8080` |
| **Railway Persistent Volume** | Single volume mounted at `/usr/src/paperless/storage` holding `data/` (SQLite DB + hook caches), `media/`, `consume/`, and `export/` |

**Login flow (simplified):**
User → Paperless (`https://<paperless-domain>/`) → Access (OIDC) → Tulip login → Access POSTs to `https://<paperless-domain>/<HOOK_SECRET>` → ASGI wrapper forwards to local `claims-hook` → hook queries DMv2 for the user's active organizations **and** Paperless access role (`Read` or `Write`) → hook ensures `<Org>-Read` & `<Org>-Write` space in Paperless → returns `groups: ["<Org>-Write"]` (or `["<Org>-Read"]`) → Paperless syncs user into that group.

**Environment used**

| Item | Value |
|---|---|
| OneWelcome tenant | `<tenant>` (gateway `https://<tenant>.gw.<oip-region-domain>`) |
| Admin Portal | `https://<admin-portal-host>/` |
| Access Admin | `https://<tenant>.gw.<oip-region-domain>/access-admin/` |
| DM-UI | `https://<tenant>.gw.<oip-region-domain>/dm-ui/` |
| Paperless-ngx public URL | `https://<paperless-domain>` (e.g. `https://paperless.up.railway.app`, Paperless-ngx v3.3.1) |
| Hook public URL | `https://<paperless-domain>/<HOOK_SECRET>` (served on the same Railway domain via `asgi_wrapper.py`) |
| Hook health check | `https://<paperless-domain>/claims-hook/health` → `ok` |

---

## Architecture — how the pieces connect

### Components (All-in-One Railway Container)

```mermaid
flowchart LR
  U(["Partner user<br/>e.g. Alice @ Wonderland"])

  subgraph OIP["OneWelcome (tenant)"]
    DM["DMv2<br/>organizations · users · roles"]
    ACC["Access (OIDC server)<br/>client: Paperless-ngx<br/>User Details Customization hook"]
    TUL["Tulip login<br/>(IdP)"]
    SVC["Service client<br/>client credentials<br/>correlation:user/org:get"]
  end

  subgraph RAILWAY["Railway.com — Single Service (0.5 vCPU / 1 GB RAM)"]
    ASGI["Granian ASGI (:8000)<br/>asgi_wrapper.py"]
    PL["Paperless-ngx v3.3.1<br/>OIDC login + group sync"]
    HOOK["claims-hook (:8080)<br/>app.py · provision.py · autoshare.py"]
    REDIS["Embedded Redis<br/>127.0.0.1:6379"]
    VOL[("Railway Volume<br/>/usr/src/paperless/storage<br/>SQLite DB · media · cache")]
  end

  U -- "HTTPS (:443)" --> ASGI
  ASGI -- "UI & /api/*" --> PL
  ASGI -- "/<HOOK_SECRET>" --> HOOK
  PL -- "OIDC login" --> ACC
  ACC -- "authenticate" --> TUL
  ACC -- "POST user + claims" --> ASGI
  HOOK -. "token" .-> SVC
  HOOK -- "GET /users/{id}/organizations<br/>GET /users/{id}/roles" --> DM
  HOOK -- "http://127.0.0.1:8000/api/<br/>(provisioner token)" --> PL
  PL --- REDIS
  PL --- VOL
  HOOK --- VOL
```

| From → To | What happens | Configured in |
|---|---|---|
| Paperless → Access | Standard OIDC login (authorization code) | Paperless `PAPERLESS_SOCIALACCOUNT_PROVIDERS` ↔ Access web client *Paperless-ngx* (§1, §6.1) |
| Access → Tulip | Access delegates authentication to the Tulip IdP | Web client → *Identity provider* (§1) |
| Access → claims-hook | At every login (`/oauth/v1/token` + `/oauth/v1/userinfo`) Access POSTs to `https://<paperless-domain>/<HOOK_SECRET>`; `asgi_wrapper.py` proxies it to `127.0.0.1:8080` | Access *Web Hooks* + client OIDC config (§4) |
| claims-hook → DMv2 | Reads the user's active organizations (`/users/{id}/organizations`) and assigned roles (`/users/{id}/roles`) | Service client (§3), `DM_BASE`, `DM_ROLES_PATH`, `OIP_TOKEN_URL` |
| claims-hook → Paperless API | Creates `<Org>-Read` & `<Org>-Write` groups, `<Org>` tag, storage path, and `<Org> - access (Read/Write)` workflow if missing; shares new uploads with `<Org>-Read` (view) and `<Org>-Write` (view+change) | `PAPERLESS_TOKEN`, `PAPERLESS_API=http://127.0.0.1:8000` (§5) |
| Paperless | Syncs the user's groups from the `groups` claim (`["<Org>-Write"]` or `["<Org>-Read"]`) | `PAPERLESS_SOCIAL_ACCOUNT_SYNC_GROUPS=true` (§6.1) |

### Login sequence

```mermaid
sequenceDiagram
    autonumber
    actor U as User (Alice)
    participant PL as Paperless-ngx (:8000)
    participant ACC as OneWelcome Access
    participant TUL as Tulip login
    participant HOOK as claims-hook (:8080)
    participant DM as DMv2

    U->>PL: open https://<paperless-domain>/
    PL->>ACC: OIDC redirect
    ACC->>TUL: authenticate
    TUL-->>ACC: user id
    ACC->>PL: POST /<HOOK_SECRET> {user.id, client.id, claims}
    PL->>HOOK: proxy to 127.0.0.1:8080
    HOOK->>DM: GET /users/{id}/organizations
    DM-->>HOOK: ["Wonderland"]
    HOOK->>DM: GET /users/{id}/roles?allProperties=true
    DM-->>HOOK: role "Paperless-User" (permission "ReadWrite") -> right="Write"
    HOOK->>PL: ensure Wonderland-Read, Wonderland-Write, tag, storage path, workflow
    HOOK-->>ACC: claims + groups:["Wonderland-Write"]
    ACC-->>PL: ID token / userinfo with groups:["Wonderland-Write"]
    PL-->>U: dashboard — Wonderland documents (Read+Write)
```

### Worked example — onboarding a new partner "Wonderland" with Read/Write roles

| Step | Who / where | Result |
|---|---|---|
| 1 | Admin, DMv2: create org **Wonderland**, attach access roles **Paperless-User** (`ReadWrite`) and/or **Paperless-Read** (`Read`) | Org exists in OneWelcome |
| 2 | Admin, DMv2: invite **Alice** (`Paperless-User`) and **Bob** (`Paperless-Read`) into Wonderland | Users set their passwords (Tulip) |
| 3 | Alice opens Paperless and signs in | Access calls `https://<paperless-domain>/<HOOK_SECRET>` |
| 4 | claims-hook queries DMv2 orgs + roles | `GROUPS <alice-id>: right=Write orgs=['Wonderland'] -> ['Wonderland-Write']` |
| 5 | claims-hook → Paperless API (first Wonderland login only) | Creates groups `Wonderland-Read` & `Wonderland-Write`, tag `Wonderland`, storage path `Wonderland`, workflow `Wonderland - access (Read/Write)` |
| 6 | Paperless group sync | Alice ∈ `Wonderland-Write`; Bob (when he logs in) ∈ `Wonderland-Read` |
| 7 | Alice uploads `Alice_in_Wonderland.pdf` | Within ~10 s: `AUTOSHARE doc … -> ['Wonderland']` (`view`: `Wonderland-Read` + `Wonderland-Write`; `change`: `Wonderland-Write`) |
| 8 | Bob (`Wonderland-Read`) and Robinson (`Despair-Write`) log in | Bob can **view** (but not edit/delete) the file; Robinson sees nothing |
| 9 | Admin removes Alice's role or ends her org membership in DMv2 | Next login: `groups: []` → all org access removed |

---

## 1. OneWelcome — Paperless OIDC client

Access Admin → **Configuration → Web clients** → client **Paperless-ngx**.

| Setting | Value |
|---|---|
| Client ID | `<PAPERLESS_CLIENT_ID>` (64-hex, generated) |
| Client secret | `<PAPERLESS_OIDC_CLIENT_SECRET>` |
| Authentication | Client secret (basic) |
| Grant type | Authorization code |
| Redirect URL | `https://<paperless-domain>/accounts/oidc/onewelcome/login/callback/` |
| Default scopes | `openid profile email` |
| Identity provider | **`<tulip-idp-id>`** (Tulip) |
| Post logout redirect | `https://<paperless-domain>/` |
| OIDC config → **User Details Customization Hook** | `Paperless groups claim` (see §4) |

> Do **not** use *Customize Access Token Web Hook* — Paperless reads userinfo/ID token, not the access token.

---

## 2. OneWelcome DMv2 — application, roles, organizations

DM-UI, context **root**.

### 2.1 Register the application
Applications → **Add application → Federated application** → select **Paperless-ngx**
- Application URL: `https://<paperless-domain>/`
- ☑ Show application in Self Service portal
- Permissions tab → Add:
  - `Read` (`paperless:read`)
  - `ReadWrite` (`paperless:readwrite`)

### 2.2 Access roles
- **`Paperless-User` (Read/Write)**: Access Roles → **Add access role** `Paperless-User` → Add applications → Paperless-ngx → permission **`ReadWrite`**.
- **`Paperless-Read` (Read-only)**: Access Roles → **Add access role** `Paperless-Read` → Add applications → Paperless-ngx → permission **`Read`**.

### 2.3 Organizations (partners)
For each partner org (demo: **Despair**, **Stark**, **Wonderland**):
1. Organizations → **Add organization** (simple name, no slashes — it becomes the Paperless group prefix/tag/folder name).
2. Organization → **Access Roles** → *Add access roles to organization* → `Paperless-User` (and `Paperless-Read` if used).
3. Switch context to the org → Users → **Invite user** → assign `Paperless-User` (or `Paperless-Read`) → Send invite.

---

## 3. OneWelcome — service client for the hook (DMv2 reader)

Access Admin → Web clients → **Add Web client**

| Setting | Value |
|---|---|
| Name | `claims-hook DM reader` |
| Client ID / secret | Generate → store as `DM_CLIENT_ID` / `DM_CLIENT_SECRET` (`<masked>`) |
| Authentication | Client secret (basic) |
| Grant type | **Client credentials** only |
| Default scopes | `correlation:user:get`, `correlation:organization:get` |

DM APIs used by the hook:
- Organizations: `GET https://<tenant>.gw.<oip-region-domain>/dm/correlation/api/v1/users/{userId}/organizations?allProperties=true&pageSize=100&pageNumber=1`
- Roles: `GET https://<tenant>.gw.<oip-region-domain>/dm/correlation/api/v1/users/{userId}/roles?allProperties=true&pageSize=100&pageNumber=1`
- Token endpoint: `https://<tenant>.gw.<oip-region-domain>/oauth/token`

> Note: `/users/{userId}/access-roles` returns HTTP 511 (`not_found`) on the DMv2 Correlation API; `/users/{userId}/roles?allProperties=true` is the active endpoint and embeds the application permissions (`ReadWrite` / `Read`) and role assignment validity dates (`relationships[].startDate` / `endDate`).

---

## 4. OneWelcome — register the webhook

Access Admin → **System → Web Hooks → Add Web Hook Configuration**

| Setting | Value |
|---|---|
| Name | `Paperless groups claim` |
| Type | **User Details Customization** |
| Endpoint | `https://<paperless-domain>/<HOOK_SECRET>` |
| Authentication | No Authentication (secret path) — *upgrade to Basic/JWT later* |

Then: Web clients → Paperless-ngx → **Edit OpenID Connect configuration** → User Details Customization Hook = `Paperless groups claim`.

---

## 5. Railway.com — All-in-One Container Build & Hook Files

Instead of running 4 separate services (`Postgres`, `Redis`, `paperless-webserver`, `claims-hook`), the Railway deployment packages everything into **1 service (`paperless-webserver`)** and **1 persistent volume (`/usr/src/paperless/storage`)**:
- **SQLite** replaces PostgreSQL (stored on the persistent volume at `/usr/src/paperless/storage/data/db.sqlite3`).
- **`redis-server`** is installed into the image and started on `127.0.0.1:6379` inside `/etc/s6-overlay/s6-rc.d/init-start/run` (before Paperless's `init-wait-for-redis` step).
- **`claims-hook`** is started in the background on `127.0.0.1:8080` via `/custom-cont-init.d/10-claims-hook.sh`.
- **`asgi_wrapper.py`** replaces `/usr/src/paperless/src/paperless/asgi.py`, intercepting `/<HOOK_SECRET>` and `/claims-hook/health` on port `8000` and proxying them to `127.0.0.1:8080`.

### 5.1 Build directory layout
```text
claims-hook/
├── Dockerfile          # extends ghcr.io/paperless-ngx/paperless-ngx:3.3.1
├── asgi_wrapper.py     # routes /<HOOK_SECRET> and /claims-hook/health on :8000 -> :8080
├── app.py              # webhook: DMv2 orgs + roles lookup -> <Org>-Read / <Org>-Write
├── provision.py        # creates <Org>-Read, <Org>-Write, tag, storage path, workflow
└── autoshare.py        # shares new uploads with <Org>-Read (view) & <Org>-Write (view+change)
```

### 5.2 `Dockerfile`
```dockerfile
FROM ghcr.io/paperless-ngx/paperless-ngx:3.3.1

USER root

RUN apt-get update && \
    apt-get install -y --no-install-recommends redis-server && \
    rm -rf /var/lib/apt/lists/*

COPY app.py provision.py autoshare.py /opt/claims-hook/
COPY asgi_wrapper.py /usr/src/paperless/src/paperless/asgi.py

RUN sed -i '/echo "\${log_prefix} paperless-ngx docker container starting..."/a redis-server --daemonize yes --bind 127.0.0.1 --protected-mode no --save "" --appendonly no' /etc/s6-overlay/s6-rc.d/init-start/run && \
    mkdir -p /custom-cont-init.d && \
    printf '#!/usr/bin/env bash\necho "[custom-init] Starting claims-hook on port 8080..."\nPORT=8080 python3 -u /opt/claims-hook/app.py &\n' > /custom-cont-init.d/10-claims-hook.sh && \
    chmod +x /custom-cont-init.d/10-claims-hook.sh
```

### 5.3 `asgi_wrapper.py`
```python
import asyncio
import logging
import os
import urllib.request

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")
django_asgi_app = get_asgi_application()

from channels.auth import AuthMiddlewareStack  # noqa: E402
from channels.routing import ProtocolTypeRouter  # noqa: E402
from channels.routing import URLRouter  # noqa: E402

from paperless.urls import websocket_urlpatterns  # noqa: E402
from paperless.version import __full_version_str__  # noqa: E402

HOOK_SECRET = os.environ.get("HOOK_SECRET", "")
HOOK_PORT = int(os.environ.get("PORT", "8080"))


def _proxy_to_hook(method: str, path: str, body: bytes):
    req = urllib.request.Request(
        f"http://127.0.0.1:{HOOK_PORT}{path}",
        data=body if method == "POST" else None,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, resp.read(), resp.headers.get("Content-Type", "text/plain")


async def http_router(scope, receive, send):
    path = scope.get("path", "")
    if (HOOK_SECRET and path.startswith(f"/{HOOK_SECRET}")) or path == "/claims-hook/health":
        target_path = "/" if path == "/claims-hook/health" else path
        method = scope.get("method", "GET")
        body = b""
        if method == "POST":
            while True:
                msg = await receive()
                body += msg.get("body", b"")
                if not msg.get("more_body", False):
                    break
        try:
            status, resp_body, ctype = await asyncio.to_thread(_proxy_to_hook, method, target_path, body)
        except Exception:
            status, resp_body, ctype = 502, b"hook unavailable", "text/plain"
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", ctype.encode()),
                (b"content-length", str(len(resp_body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": resp_body})
        return
    await django_asgi_app(scope, receive, send)


application = ProtocolTypeRouter(
    {
        "http": http_router,
        "websocket": AuthMiddlewareStack(URLRouter(websocket_urlpatterns)),
    },
)

logger = logging.getLogger("paperless.asgi")
logger.info(f"[init] Paperless-ngx version: v{__full_version_str__}")
```

### 5.4 Logic summary (`app.py`, `provision.py`, `autoshare.py`)
- **`app.py`** — validates secret path `/<HOOK_SECRET>`; acts only for `PAPERLESS_CLIENT_ID`; fetches a cached client-credentials token; calls:
  1. `GET /users/{id}/organizations?allProperties=true&pageSize=100&pageNumber=1` → filters `status == ENABLED` and active `is_member_of` date ranges, excluding `root`.
  2. `GET /users/{id}/roles?allProperties=true&pageSize=100&pageNumber=1` → filters `status == ENABLED` and active `is_assigned_to` date ranges; recursively extracts all lower-cased strings and matches against `WRITE_TOKENS` (`paperless:readwrite,paperless-user,readwrite`) or `READ_TOKENS` (`paperless:read,paperless-read,read`). `Write` wins if a user holds both.
  - If `right` and `orgs` are present, calls `provision.ensure_orgs(orgs)` and sets `claims["groups"] = [f"{o}-{right}" for o in orgs]`; otherwise sets `claims["groups"] = []`. Falls back to `CACHE_FILE` (`/usr/src/paperless/storage/data/groups-cache.json`) on network failure.
- **`provision.py`** — for each org `<Org>`, idempotently creates/updates:
  - Group `<Org>-Read` (permissions cloned from `TEMPLATE_READ`, default `Template-Read`)
  - Group `<Org>-Write` (permissions cloned from `TEMPLATE_WRITE`, default `Template-Write`)
  - Tag `<Org>` and Storage Path `<Org>` (`<Org>/{{ created_year }}/{{ title }}`) with object permissions `view = [Read, Write]`, `change = [Write]` (migrating legacy flat-group tags/storage paths automatically via `PATCH`)
  - Workflow `<Org> - access (Read/Write)` (triggers: consume path `*/<org>/*` or document added with tag `<Org>`; actions: assign tag, storage path, `view = [Read, Write]`, `change = [Write]`), while automatically disabling any legacy `<Org> - share with org` workflow.
- **`autoshare.py`** — every 10 s fetches newest documents (`ordering=-id`, filtered client-side by `id > last_id`); identifies any org `<Org>` that has a tag `<Org>` plus both `<Org>-Read` and `<Org>-Write` groups; for new documents owned by a member of `<Org>-Read` or `<Org>-Write`, grants `view` to `<Org>-Read` + `<Org>-Write`, `change` to `<Org>-Write`, and adds the `<Org>` tag. Persists state in `AUTOSHARE_STATE` (`/usr/src/paperless/storage/data/autoshare-state.json`).

---

## 6. Railway.com Setup & Environment Variables

### 6.1 Create Project, Service, Volume, and Domain via Railway CLI
```bash
# 1. Link to your Railway project and production environment
railway link

# 2. Add the paperless-webserver service and attach a single persistent volume
railway add --service paperless-webserver --image ghcr.io/paperless-ngx/paperless-ngx:3.3.1
railway volume add --service <PAPERLESS_SERVICE_UUID> --mount-path /usr/src/paperless/storage

# 3. Assign the Railway public domain on port 8000
railway domain paperless.up.railway.app --service paperless-webserver --port 8000
```

### 6.2 Environment Variables on `paperless-webserver`

| Variable | Value | Purpose |
|---|---|---|
| `PAPERLESS_URL` | `https://<paperless-domain>` | Public base URL (e.g. `https://paperless.up.railway.app`) |
| `PAPERLESS_ALLOWED_HOSTS` | `<paperless-domain>,paperless-webserver.railway.internal,localhost,127.0.0.1` | Allowed HTTP `Host` headers |
| `PAPERLESS_CSRF_TRUSTED_ORIGINS` | `https://<paperless-domain>` | CSRF trusted origins |
| `PAPERLESS_BIND_ADDR` | `::` | Listen on IPv6 + IPv4 |
| `PAPERLESS_PORT` | `8000` | Granian HTTP port |
| `PAPERLESS_REDIS` | `redis://127.0.0.1:6379` | Embedded Redis instance |
| `PAPERLESS_DATA_DIR` | `/usr/src/paperless/storage/data` | SQLite DB (`db.sqlite3`), search index, classifier |
| `PAPERLESS_MEDIA_ROOT` | `/usr/src/paperless/storage/media` | Document originals, archive PDFs, thumbnails |
| `PAPERLESS_CONSUMPTION_DIR` | `/usr/src/paperless/storage/consume` | Consumption folder on the single volume |
| `PAPERLESS_EXPORT_DIR` | `/usr/src/paperless/storage/export` | `document_exporter` / `document_importer` folder |
| `PAPERLESS_SECRET_KEY` | `<random-secret-key>` | Django secret key |
| `PAPERLESS_ADMIN_USER` | `admin` | Local Paperless superuser |
| `PAPERLESS_ADMIN_PASSWORD` | `<admin-password>` | Local Paperless superuser password |
| `PAPERLESS_OCR_LANGUAGE` | `eng` | Default OCR language |
| `PAPERLESS_TIME_ZONE` | `UTC` | Server timezone |
| `PAPERLESS_WEBSERVER_WORKERS` | `1` | Minimal memory footprint |
| `PAPERLESS_TASK_WORKERS` | `1` | Minimal memory footprint |
| `PAPERLESS_APPS` | `allauth.socialaccount.providers.openid_connect` | Enable OIDC provider |
| `PAPERLESS_SOCIAL_AUTO_SIGNUP` | `true` | Auto-create Paperless users on first OIDC login |
| `PAPERLESS_SOCIALACCOUNT_ALLOW_SIGNUPS` | `true` | Allow OIDC signups |
| `PAPERLESS_ACCOUNT_EMAIL_VERIFICATION` | `none` | Skip email verification for OIDC users |
| `PAPERLESS_SOCIAL_ACCOUNT_SYNC_GROUPS` | `true` | Sync `groups` claim on every OIDC login |
| `PAPERLESS_SOCIAL_ACCOUNT_SYNC_GROUPS_CLAIM` | `groups` | Claim name returned by `claims-hook` |
| `PAPERLESS_SOCIALACCOUNT_PROVIDERS` | `{"openid_connect":{"SCOPE":["openid","profile","email"],"OAUTH_PKCE_ENABLED":true,"APPS":[{"provider_id":"onewelcome","name":"OneWelcome","client_id":"<PAPERLESS_CLIENT_ID>","secret":"<PAPERLESS_OIDC_CLIENT_SECRET>","settings":{"server_url":"https://<tenant>.gw.<oip-region-domain>/oauth/.well-known/openid-configuration","token_auth_method":"client_secret_basic"}}]}}` | OneWelcome OIDC configuration |
| `PAPERLESS_LOGOUT_REDIRECT_URL` | `https://<tenant>.gw.<oip-region-domain>/oauth/v1/logout?client_id=<PAPERLESS_CLIENT_ID>&post_logout_redirect_uri=https%3A%2F%2F<paperless-domain>%2F` | Single sign-out via OneWelcome |
| `HOOK_SECRET` | `<openssl rand -hex 24>` | Secret webhook path (`/<HOOK_SECRET>`) |
| `OIP_TOKEN_URL` | `https://<tenant>.gw.<oip-region-domain>/oauth/token` | OneWelcome OAuth2 token URL |
| `DM_BASE` | `https://<tenant>.gw.<oip-region-domain>/dm/correlation/api/v1` | OneWelcome DMv2 Correlation API base URL |
| `DM_ROLES_PATH` | `/users/{id}/roles?allProperties=true&pageSize=100&pageNumber=1` | DMv2 user roles endpoint |
| `DM_CLIENT_ID` | `<DM_CLIENT_ID>` | Service client ID (§3) |
| `DM_CLIENT_SECRET` | `<DM_CLIENT_SECRET>` | Service client secret (§3) |
| `DM_TIMEOUT` | `10` | HTTP timeout (seconds) for DMv2 calls |
| `PAPERLESS_CLIENT_ID` | `<PAPERLESS_CLIENT_ID>` | Filter webhook executions to Paperless OIDC client |
| `EXCLUDE_ORGS` | `root` | Ignore DMv2 root organization |
| `PAPERLESS_API` | `http://127.0.0.1:8000` | Localhost Paperless API inside the container |
| `PAPERLESS_HOST` | `<paperless-domain>` | `Host` header sent by `provision.py` / `autoshare.py` |
| `PAPERLESS_TOKEN` | `<provisioner-api-token>` | API token of superuser `provisioner` |
| `TEMPLATE_READ` | `Template-Read` | Template group for `<Org>-Read` |
| `TEMPLATE_WRITE` | `Template-Write` | Template group for `<Org>-Write` |
| `AUTO_PROVISION` | `1` | Enable auto-provisioning on login |
| `AUTOSHARE` | `1` | Enable background upload auto-sharing |
| `AUTOSHARE_INTERVAL` | `10` | Poll interval (seconds) for new uploads |
| `CACHE_FILE` | `/usr/src/paperless/storage/data/groups-cache.json` | Persistent groups cache on volume |
| `AUTOSHARE_STATE` | `/usr/src/paperless/storage/data/autoshare-state.json` | Persistent autoshare state on volume |
| `DEBUG` | `1` (`0` in production) | Log DMv2 payloads |

### 6.3 Deploy the All-in-One Container
```bash
railway service source disconnect --service paperless-webserver
railway up ./claims-hook --path-as-root --service paperless-webserver --ci
```

### 6.4 Create `provisioner` Token and `Template-Read` / `Template-Write` Groups
Once the container is running, initialize the `provisioner` superuser token and the two template groups via `railway ssh`:
```bash
railway ssh --service paperless-webserver -- python3 /usr/src/paperless/src/manage.py shell -c '
from django.contrib.auth.models import User, Group, Permission
from rest_framework.authtoken.models import Token

# 1. Provisioner superuser & API token
u, _ = User.objects.get_or_create(username="provisioner", defaults={"email": "provisioner@localhost", "is_superuser": True, "is_staff": True})
u.is_superuser = True; u.is_staff = True; u.save()
tok, _ = Token.objects.get_or_create(user=u)
print("PAPERLESS_TOKEN =", tok.key)

# 2. Template-Write (36 permissions: full CRUD on documents, tags, correspondents, documenttypes, storagepaths, notes, customfields, savedviews, uisettings)
models = ("correspondent", "customfield", "document", "documenttype", "note", "savedview", "storagepath", "tag", "uisettings")
write_perms = list(Permission.objects.filter(content_type__model__in=models))
read_perms  = [p for p in write_perms if p.codename.startswith("view_") or "uisettings" in p.codename]

tw, _ = Group.objects.get_or_create(name="Template-Write")
tw.permissions.set(write_perms)

tr, _ = Group.objects.get_or_create(name="Template-Read")
tr.permissions.set(read_perms)
print("Template-Write perms:", tw.permissions.count(), "Template-Read perms:", tr.permissions.count())
'
```
Set `PAPERLESS_TOKEN` in Railway variables if newly generated:
```bash
railway variable set PAPERLESS_TOKEN=<printed-token> --service paperless-webserver
```

---

## 7. Backup & Restore on Railway.com

### 7.1 Backup (`backup-railway.sh`)
Exports all documents/metadata via `document_exporter`, copies the live `db.sqlite3` and cache files from the Railway volume, and saves all Railway environment variables and `claims-hook` source files locally:
```bash
#!/usr/bin/env bash
set -euo pipefail

BACKUP_TS=$(date +"%Y%m%d_%H%M%S")
LOCAL_BKP="$HOME/paperless-ngx-backup-railway-$BACKUP_TS"
VOLUME_ID="<PAPERLESS_VOLUME_UUID>"

mkdir -p "$LOCAL_BKP/export" "$LOCAL_BKP/data" "$LOCAL_BKP/claims-hook"

railway ssh --service paperless-webserver -- sh -c \
  "mkdir -p /usr/src/paperless/storage/export/$BACKUP_TS && chmod 777 /usr/src/paperless/storage/export/$BACKUP_TS && document_exporter --no-progress-bar /usr/src/paperless/storage/export/$BACKUP_TS -z"

railway volume files --volume "$VOLUME_ID" download "/export/$BACKUP_TS" "$LOCAL_BKP/export/$BACKUP_TS" --overwrite --json
railway volume files --volume "$VOLUME_ID" download "/data/db.sqlite3" "$LOCAL_BKP/data/db.sqlite3" --overwrite --json
railway volume files --volume "$VOLUME_ID" download "/data/groups-cache.json" "$LOCAL_BKP/data/groups-cache.json" --overwrite --json 2>/dev/null || true
railway volume files --volume "$VOLUME_ID" download "/data/autoshare-state.json" "$LOCAL_BKP/data/autoshare-state.json" --overwrite --json 2>/dev/null || true

railway variable list --service paperless-webserver --json > "$LOCAL_BKP/railway-variables.json"
chmod 600 "$LOCAL_BKP/railway-variables.json"
railway status --json > "$LOCAL_BKP/railway-status.json"
railway volume list --json > "$LOCAL_BKP/railway-volumes.json"
```

### 7.2 Restore / Revert (`restore-railway.sh`)
Restores environment variables, uploads `db.sqlite3` back to the Railway volume, and redeploys the container:
```bash
#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VOLUME_ID="<PAPERLESS_VOLUME_UUID>"

railway volume files --volume "$VOLUME_ID" upload "$SCRIPT_DIR/data/db.sqlite3" "/data/db.sqlite3" --overwrite --json
railway up "$SCRIPT_DIR/claims-hook" --path-as-root --service paperless-webserver --ci
```

---

## 8. Verification checklist

| Test | Expected |
|---|---|
| `GET https://<paperless-domain>/accounts/login/` | `HTTP/2 200` (Paperless login page with OneWelcome button) |
| `GET https://<paperless-domain>/claims-hook/health` | `HTTP/2 200` (`ok`) |
| `POST https://<paperless-domain>/<HOOK_SECRET>` with test user payload | Returns `{"claims": {..., "groups": ["<Org>-Write"]}}` (or `["<Org>-Read"]`) |
| `railway logs --service paperless-webserver` after login | `DM ORGS RESPONSE …`, `DM ROLES RESPONSE …`, `GROUPS <id>: right=Write orgs=['<Org>'] -> ['<Org>-Write']` |
| First login for a new org `<Org>` | Creates `<Org>-Read`, `<Org>-Write`, tag `<Org>`, storage path `<Org>`, workflow `<Org> - access (Read/Write)` |
| Upload PDF as `<Org>-Write` user | `AUTOSHARE doc <id> '<title>' -> ['<Org>']` within ~10 s; `<Org>-Read` can view, `<Org>-Write` can view+edit, other orgs cannot see it |
| Remove user's Paperless role or end org membership in DMv2 | Next login returns `groups: []` → user sees no documents |
| Partner login → Logout → Partner login | Redirects through OneWelcome `/oauth/v1/logout` and prompts for credentials again |
