# OneWelcome B2B × Paperless-ngx — Reproduction Runbook

> **Railway.com deployment:** for the single-container setup (Paperless-ngx + SQLite + embedded Redis + claims-hook in one service) see **[README-railway.md](README-railway.md)**. This runbook covers the **Docker Compose host + Cloudflare Tunnel** setup. Both use the same `claims-hook/` code and the same **Read / Write** access model (`<Org>-Read` / `<Org>-Write`).

> Generic, anonymised write-up of a demo setup. All tenant names, domains, IDs and secrets are placeholders.

Step-by-step record of how the OneWelcome (OIP) B2B demo with Paperless-ngx was built, so it can be rebuilt later.

> **Masking:** secrets, tokens and passwords are replaced with `<…>` placeholders. Tenant-specific IDs are shown where they are needed to reproduce the setup; replace them with your own values in a new tenant.

---

## 0. Overview

**Goal:** External partner organizations managed in OneWelcome DMv2 automatically get their own isolated space in Paperless-ngx, with **Read-Only (`<Org>-Read`)** or **Read-Write (`<Org>-Write`)** permissions driven by the user's DMv2 access role.

| Component | Role |
|---|---|
| OneWelcome **DMv2** | Source of truth: organizations, users, memberships, and access roles (`Paperless-User` → `ReadWrite`, `Paperless-Read` → `Read`) |
| OneWelcome **Access** | OIDC server for the `Paperless-ngx` client; calls a *User Details Customization* hook at each login |
| **Tulip** login (IdP `<tulip-idp-id>`) | Authenticates the users (DMv2 users live here) |
| **claims-hook** (Docker) | Webhook: looks up the user's DMv2 organizations **and** Paperless access role → returns `groups` claim (`<Org>-Read` or `<Org>-Write`); auto-provisions org spaces in Paperless; auto-shares uploads |
| **Paperless-ngx** | Document app; OIDC login + group sync; per-org `<Org>-Read` / `<Org>-Write` groups, tag, storage path, workflow |

**Login flow (simplified):** User → Paperless → Access (OIDC) → Tulip login → Access calls claims-hook → hook asks DMv2 for the user's orgs **and** access role (`Read` or `Write`) → hook ensures `<Org>-Read` & `<Org>-Write` space in Paperless → returns `groups: ["<Org>-Write"]` (or `["<Org>-Read"]`) → Paperless syncs user into that group.

**Environment used**

| Item | Value |
|---|---|
| OneWelcome tenant | `<tenant>` (gateway `https://<tenant>.gw.<oip-region-domain>`) |
| Admin Portal | `https://<admin-portal-host>/` |
| Access Admin | `https://<tenant>.gw.<oip-region-domain>/access-admin/` |
| DM-UI | `https://<tenant>.gw.<oip-region-domain>/dm-ui/` |
| IO | `https://<tenant>.gw.<oip-region-domain>/io/` |
| Paperless-ngx | `https://paperless.<your-domain>` (v3.3.1, Docker) |
| Hook public URL | `https://hook.<your-domain>/<HOOK_SECRET>` (Cloudflare Tunnel) |

---


## Architecture — how the pieces connect

### Components

```mermaid
flowchart LR
  U([Partner user<br/>e.g. Alice @ Wonderland])

  subgraph OIP["OneWelcome (tenant)"]
    DM["DMv2<br/>organizations · users · roles"]
    ACC["Access (OIDC server)<br/>client: Paperless-ngx<br/>User Details Customization hook"]
    TUL["Tulip login<br/>(IdP)"]
    SVC["Service client<br/>client credentials<br/>correlation:user/org:get"]
  end

  subgraph HOST["Docker host"]
    CF["Reverse proxy / tunnel<br/>https://hook.&lt;your-domain&gt;"]
    HOOK["claims-hook<br/>app.py · provision.py · autoshare.py"]
    PL["Paperless-ngx<br/>OIDC login + group sync"]
    DATA[("claims-hook-data<br/>groups cache · autoshare state")]
  end

  U -- browser --> PL
  PL -- "OIDC login" --> ACC
  ACC -- "authenticate" --> TUL
  ACC -- "POST user + claims<br/>(each login)" --> CF --> HOOK
  HOOK -. "token" .-> SVC
  HOOK -- "GET /users/{id}/organizations<br/>GET /users/{id}/roles" --> DM
  HOOK -- "REST API (provisioner token)<br/>create org space · share uploads" --> PL
  HOOK --- DATA
```

| From → To | What happens | Configured in |
|---|---|---|
| Paperless → Access | Standard OIDC login (authorization code) | Paperless `PAPERLESS_SOCIALACCOUNT_PROVIDERS` ↔ Access web client *Paperless-ngx* (§1, §6.1) |
| Access → Tulip | Access delegates authentication to the Tulip IdP | Web client → *Identity provider* (§1) |
| Access → claims-hook | At every login (token + userinfo) Access POSTs the user and claims; the hook may add claims | Access *Web Hooks* + client OIDC config (§4) |
| claims-hook → DMv2 | Reads the user's active organizations (`/users/{id}/organizations`) and assigned roles (`/users/{id}/roles`) | Service client (§3), `DM_BASE`, `DM_ROLES_PATH`, `OIP_TOKEN_URL` |
| claims-hook → Paperless API | Creates `<Org>-Read` & `<Org>-Write` groups, `<Org>` tag, storage path and `<Org> - access (Read/Write)` workflow if missing; shares new uploads with `<Org>-Read` (view) and `<Org>-Write` (view+change) | `PAPERLESS_TOKEN`, `PAPERLESS_API` (§5) |
| Paperless | Syncs the user's groups from the `groups` claim (`["<Org>-Write"]` or `["<Org>-Read"]`) | `PAPERLESS_SOCIAL_ACCOUNT_SYNC_GROUPS=true` (§6.1) |

### Login sequence

```mermaid
sequenceDiagram
    autonumber
    actor U as User (Alice)
    participant PL as Paperless-ngx
    participant ACC as OneWelcome Access
    participant TUL as Tulip login
    participant HOOK as claims-hook
    participant DM as DMv2

    U->>PL: open Paperless
    PL->>ACC: OIDC redirect
    ACC->>TUL: authenticate
    TUL-->>ACC: user id
    ACC->>HOOK: POST {user.id, client.id, claims}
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
| 3 | Alice opens Paperless and signs in | Access calls the hook |
| 4 | claims-hook queries DMv2 orgs + roles | `GROUPS <alice-id>: right=Write orgs=['Wonderland'] -> ['Wonderland-Write']` |
| 5 | claims-hook → Paperless API (first Wonderland login only) | Creates groups `Wonderland-Read` & `Wonderland-Write`, tag `Wonderland`, storage path `Wonderland`, workflow `Wonderland - access (Read/Write)` |
| 6 | Paperless group sync | Alice ∈ `Wonderland-Write`; Bob (when he logs in) ∈ `Wonderland-Read` |
| 7 | Alice uploads `Alice_in_Wonderland.pdf` | within ~10 s: `AUTOSHARE doc … -> ['Wonderland']` (`view`: `Wonderland-Read` + `Wonderland-Write`; `change`: `Wonderland-Write`) |
| 8 | Bob (`Wonderland-Read`) and Robinson (`Despair-Write`) log in | Bob can **view** (but not edit/delete) the file; Robinson sees nothing |
| 9 | Admin removes Alice's role or ends her org membership in DMv2 | next login: `groups: []` → all org access removed |

No Paperless admin action is needed for steps 3–9.

---

## 1. OneWelcome — Paperless OIDC client

Access Admin → **Configuration → Web clients** → client **Paperless-ngx**.

| Setting | Value |
|---|---|
| Client ID | `<PAPERLESS_CLIENT_ID>` (64-hex, generated) |
| Client secret | `<PAPERLESS_CLIENT_SECRET>` |
| Authentication | Client secret (basic) |
| Grant type | Authorization code |
| Redirect URL | `https://paperless.<your-domain>/accounts/oidc/onewelcome/login/callback/` |
| Default scopes | `openid profile email` (+ `paperless`, optional/unused) |
| Identity provider | **`<tulip-idp-id>`** (Tulip) |
| Post logout redirect | `https://paperless.<your-domain>/` |
| OIDC config → **User Details Customization Hook** | `Paperless groups claim` (see §4) |

> Do **not** use *Customize Access Token Web Hook* — Paperless reads userinfo/ID token, not the access token.

---

## 2. OneWelcome DMv2 — application, roles, organizations

DM-UI, context **root**.

### 2.1 Register the application
Applications → **Add application → Federated application** → select **Paperless-ngx**
- Application URL: `https://paperless.<your-domain>/`
- ☑ Show application in Self Service portal
- Permissions tab → Add: `Read` (`paperless:read`), `ReadWrite` (`paperless:readwrite`)

### 2.2 Access roles
- **`Paperless-User` (Read/Write)**: Access Roles → **Add access role** `Paperless-User` → Add applications → Paperless-ngx → permission **`ReadWrite`**.
- **`Paperless-Read` (Read-only)**: Access Roles → **Add access role** `Paperless-Read` → Add applications → Paperless-ngx → permission **`Read`**.

### 2.3 Organizations (partners)
For each partner org (demo: **Despair**, **Stark**, **Wonderland**):
1. Organizations → **Add organization** (simple name, no slashes — it becomes the Paperless group prefix/tag/folder name).
2. Organization → **Access Roles** → *Add access roles to organization* → `Paperless-User` (and `Paperless-Read` if used).
3. Switch context to the org → Users → **Invite user** → assign `Paperless-User` (or `Paperless-Read`) → Send invite.

> Org membership decides **which** space a user gets; the access role decides **Read or Write**. The hook reads both from DMv2 (`/users/{id}/organizations` and `/users/{id}/roles`). If a user holds both roles, `Write` wins; with no Paperless role the user gets `groups: []`.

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
| Endpoint | `https://hook.<your-domain>/<HOOK_SECRET>` |
| Authentication | No Authentication (secret path) — *upgrade to Basic/JWT later* |

Then: Web clients → Paperless-ngx → **Edit OpenID Connect configuration** → User Details Customization Hook = `Paperless groups claim`.

**Hook contract observed** (Access → hook, POST, called twice per login: `/oauth/v1/token` and `/oauth/v1/userinfo`):
```json
{
  "user":   { "id": "<user-id>" },
  "client": { "id": "<client-id>" },
  "scopes": ["profile","openid","email"],
  "claims": { "sub": "…", "email": "…", "name": "…", "…": "…" },
  "executionContext": { "triggeredBy": "/oauth/v1/token", "correlationId": "…" },
  "contextCustomParams": {}
}
```
**Reply:** same object with `claims.groups` added. (Claims `iss`, `aud`, `sub`, `group_permissions` are protected.)

> An IO *Webhook* flow URL (`/io/flow/api/webhook?...`) was tried first and returned **405** — Access cannot call IO webhook flows this way. Use an external endpoint.

---

## 5. Docker host — claims-hook

Folder: `/opt/paperless/` (same compose project as Paperless).

### 5.1 Files
```
/opt/paperless/
├── docker-compose.yml
├── docker-compose.env          # Paperless settings
├── .env                        # secrets (chmod 600)
├── claims-hook/
│   ├── app.py                  # webhook: DMv2 orgs + roles → <Org>-Read / <Org>-Write (+ cache fallback)
│   ├── provision.py            # create <Org>-Read, <Org>-Write, tag, storage path, workflow
│   ├── autoshare.py            # share new uploads: <Org>-Read (view), <Org>-Write (view+change), every 10 s
│   ├── Dockerfile              # Railway all-in-one image only (not used by Docker Compose)
│   └── asgi_wrapper.py         # Railway all-in-one image only (not used by Docker Compose)
└── claims-hook-data/           # groups-cache.json, autoshare-state.json
```

### 5.2 `docker-compose.yml` (service excerpt)
Full stack: see [`docker-compose.example.yml`](docker-compose.example.yml). The claims-hook service:
```yaml
  claims-hook:
    image: python:3.12-alpine
    container_name: paperless-claims-hook
    restart: unless-stopped
    working_dir: /app
    volumes:
      - ./claims-hook:/app:ro
      - ./claims-hook-data:/data
    command: ["python", "-u", "app.py"]
    ports:
      - "127.0.0.1:8080:8080"          # never bind a public IP; expose via HTTPS tunnel/proxy
    environment:
      HOOK_SECRET: ${HOOK_SECRET}
      OIP_TOKEN_URL: "https://<tenant>.gw.<oip-region-domain>/oauth/token"            # required
      DM_BASE: "https://<tenant>.gw.<oip-region-domain>/dm/correlation/api/v1"        # required
      DM_CLIENT_ID: ${DM_CLIENT_ID}
      DM_CLIENT_SECRET: ${DM_CLIENT_SECRET}
      PAPERLESS_CLIENT_ID: ${PAPERLESS_CLIENT_ID}    # only act for this OIDC client
      EXCLUDE_ORGS: "root"
      DEBUG: "0"                                     # "1" while testing (logs DM responses)
      # provisioning + autoshare
      PAPERLESS_TOKEN: ${PAPERLESS_TOKEN}
      PAPERLESS_API: "http://paperless-webserver:8000"
      PAPERLESS_HOST: "paperless.<your-domain>"      # must match PAPERLESS_URL host
      DM_ROLES_PATH: "/users/{id}/roles?allProperties=true&pageSize=100&pageNumber=1"
      TEMPLATE_READ: "Template-Read"                 # view-only template group (§6.2)
      TEMPLATE_WRITE: "Template-Write"               # read-write template group (§6.2)
      AUTO_PROVISION: "1"
      AUTOSHARE: "1"
      AUTOSHARE_INTERVAL: "10"
```

### 5.3 `.env` (masked)
See [`.env.example`](.env.example) for the full list. Hook-related values:
```env
HOOK_SECRET=<openssl rand -hex 24>
DM_CLIENT_ID=<from §3>
DM_CLIENT_SECRET=<from §3>
PAPERLESS_CLIENT_ID=<from §1>
PAPERLESS_TOKEN=<API token of Paperless user "provisioner">
```

### 5.4 Logic summary
Same code as the Railway deployment ([README-railway.md](README-railway.md) §5.4); only `PAPERLESS_API` differs (`http://paperless-webserver:8000` here, `http://127.0.0.1:8000` on Railway).
- **app.py** — validates secret path; only for `PAPERLESS_CLIENT_ID`; gets client-credentials token (cached); calls:
  1. `GET /users/{id}/organizations?allProperties=true&pageSize=100&pageNumber=1` → keeps `status == ENABLED` orgs with a currently valid `is_member_of` relationship (start/end dates), excluding `root`.
  2. `GET /users/{id}/roles?allProperties=true&pageSize=100&pageNumber=1` (`DM_ROLES_PATH`) → keeps `status == ENABLED` roles with a currently valid `is_assigned_to` relationship; matches all lower-cased strings against `WRITE_TOKENS` (`paperless:readwrite,paperless-user,readwrite`) or `READ_TOKENS` (`paperless:read,paperless-read,read`). `Write` wins if a user holds both.
  - If `right` and `orgs` are present → `provision.ensure_orgs(orgs)` and `claims["groups"] = [f"{o}-{right}" for o in orgs]`; otherwise `claims["groups"] = []`. On DMv2 failure → last-known groups from `/data/groups-cache.json`, else claims unchanged. Logs with secret masked.
- **provision.py** — for each org `<Org>`, idempotently creates: group `<Org>-Read` (permissions cloned from `TEMPLATE_READ`), group `<Org>-Write` (cloned from `TEMPLATE_WRITE`), tag `<Org>` and storage path `<Org>` (`<Org>/{{ created_year }}/{{ title }}`) with object permissions `view = [Read, Write]`, `change = [Write]` (existing legacy tags/storage paths are migrated via `PATCH`), and workflow `<Org> - access (Read/Write)` (triggers: consume path `*/<org>/*` or document added with tag `<Org>`; action: assign tag, storage path, `view = [Read, Write]`, `change = [Write]`). Any legacy `<Org> - share with org` workflow is disabled. Uses `Accept: application/json` (Paperless 3.3.1 accepts API v9/v10 only). In-memory "done" cache → restart hook if an org space is deleted manually.
- **autoshare.py** — every 10 s one GET of newest documents (`ordering=-id`, filtered client-side by `id > last_id`); an org is a tag `<Org>` that has both `<Org>-Read` and `<Org>-Write` groups; for new docs owned by a non-superuser member of those groups → `bulk_edit set_permissions` (merge: `view` to `<Org>-Read` + `<Org>-Write`, `change` to `<Org>-Write`) + `modify_tags` add `<Org>` tag. State in `/data/autoshare-state.json`.

### 5.5 Expose via Cloudflare Tunnel
`hook.<your-domain>` → `http://localhost:8080`. Health check: `GET https://hook.<your-domain>/` → `ok`.

### 5.6 Provisioning account
```bash
cd /opt/paperless
docker compose exec webserver python3 manage.py createsuperuser --username provisioner --email provisioner@localhost
docker compose exec webserver python3 manage.py shell -c \
 "from rest_framework.authtoken.models import Token; from django.contrib.auth.models import User; print(Token.objects.get_or_create(user=User.objects.get(username='provisioner'))[0].key)"
# put the token into .env as PAPERLESS_TOKEN — never commit it
```

---

## 6. Paperless-ngx configuration

### 6.1 OIDC
Non-secret settings in `docker-compose.env` (see [`docker-compose.env.example`](docker-compose.env.example)):
```env
PAPERLESS_APPS=allauth.socialaccount.providers.openid_connect
PAPERLESS_SOCIAL_AUTO_SIGNUP=true
PAPERLESS_SOCIALACCOUNT_ALLOW_SIGNUPS=true
PAPERLESS_ACCOUNT_EMAIL_VERIFICATION=none
PAPERLESS_SOCIAL_ACCOUNT_SYNC_GROUPS=true
PAPERLESS_SOCIAL_ACCOUNT_SYNC_GROUPS_CLAIM=groups
#PAPERLESS_SOCIAL_ACCOUNT_DEFAULT_GROUPS=   # do not use an internal group; groups come from the claim
```
The provider JSON is set in `docker-compose.yml` (webserver `environment:`) so the client secret is interpolated from `.env` instead of being stored in `docker-compose.env`:
```yaml
      PAPERLESS_SOCIALACCOUNT_PROVIDERS: >-
        {"openid_connect":{"SCOPE":["openid","profile","email"],"OAUTH_PKCE_ENABLED":true,
        "APPS":[{"provider_id":"onewelcome","name":"OneWelcome",
        "client_id":"${PAPERLESS_CLIENT_ID}","secret":"${PAPERLESS_OIDC_CLIENT_SECRET}",
        "settings":{"server_url":"https://<tenant>.gw.<oip-region-domain>/oauth/.well-known/openid-configuration",
        "token_auth_method":"client_secret_basic"}}]}}
```
> `token_auth_method: client_secret_basic` matches the Access client's *Client secret (basic)* setting; without it django-allauth may use `client_secret_post`.

### 6.1a Single sign-out (Logout ends the OneWelcome session too)
By default Paperless' **Logout** only ends the Paperless session; the OneWelcome session stays active, so the next *Partner login* signs straight back in.
Send every logout through the OneWelcome `end_session_endpoint` (from `/.well-known/openid-configuration` → `https://<tenant>.gw.<oip-region-domain>/oauth/v1/logout`), which then returns to Paperless. Add to the webserver `environment:` in `docker-compose.yml`:
```yaml
      PAPERLESS_LOGOUT_REDIRECT_URL: "https://<tenant>.gw.<oip-region-domain>/oauth/v1/logout?client_id=${PAPERLESS_CLIENT_ID}&post_logout_redirect_uri=https%3A%2F%2Fpaperless.<your-domain>%2F"
```
Apply with `docker compose up -d webserver`.

- `post_logout_redirect_uri` must exactly match the Access client's **Post logout redirect** (§1, `https://paperless.<your-domain>/`).
- Paperless doesn't send `id_token_hint`, so the client is identified by `client_id`.
- The setting applies to **all** logouts, including local accounts such as `admin`: they pass briefly through OneWelcome (no session to end) and land back on the Paperless sign-in page.
- Single sign-out also ends the OneWelcome session for any other app using it in the same browser.

### 6.2 Template groups (`Template-Read` / `Template-Write`)
`provision.py` clones permissions from two template groups when it creates `<Org>-Read` / `<Org>-Write`. Create them once (together with the `provisioner` API token from §5.6, if not done yet) — same snippet as [README-railway.md](README-railway.md) §6.4:
```bash
cd /opt/paperless
docker compose exec webserver python3 manage.py shell -c '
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
# put the printed token into .env as PAPERLESS_TOKEN (if new) — never commit it
```
Expected: `Template-Write` 36 permissions, `Template-Read` 12 (view-only on the same models, plus UI settings so users can save their preferences). Neither template has User/Group/Workflow/Admin rights; never superuser. Users do **not** join the template groups — they only serve as permission sources.

No org space needs to be created manually: the first login of a user in a new org creates `<Org>-Read`, `<Org>-Write`, tag, storage path and workflow automatically.

> Paperless never creates groups from the claim — the hook's `provision.py` does it.
> Users cannot open the per-document permission dialog (403 on `/api/users/`) — intentional, to avoid cross-org user listing; `autoshare.py` handles sharing.

---

## 7. Verification checklist

| Test | Expected |
|---|---|
| `docker logs --tail 30 paperless-claims-hook` after a login | `HOOK REQUEST from /oauth/v1/token` and `/userinfo`, `DM ORGS RESPONSE …`, `DM ROLES RESPONSE …`, `GROUPS <id>: right=Write orgs=['<Org>'] -> ['<Org>-Write']` |
| New org + first user login | `PROVISION …` lines for `<Org>-Read`, `<Org>-Write`, tag, storage path, workflow `<Org> - access (Read/Write)`; user in `<Org>-Write` or `<Org>-Read` (log in twice if sync ran before creation) |
| Upload as `<Org>-Write` user | `AUTOSHARE doc <id> '<title>' -> ['<Org>']` within ~10 s; `<Org>-Read` can view, `<Org>-Write` can view+edit, other orgs can't see it |
| Remove user from group in Paperless, log in again | Group restored (DMv2 is source of truth) |
| Remove the user's Paperless role or end org membership in DMv2 (end date in past) | `groups: []` → group removed at next login |
| Partner login → Logout → Partner login | OneWelcome asks for credentials again (single sign-out) |
| Local `admin` → Logout | Brief redirect via OneWelcome, back on the Paperless sign-in page |
| Access Admin → Activity | No `USER DETAILS CUSTOMIZATION WEB HOOK FAILED` events |

---

## 8. Things tried and rolled back (lessons learned)

| Attempt | Result |
|---|---|
| IO *Webhook* flow as Access hook | 405 — not callable by Access web hook; replaced by Docker hook |
| Switch Paperless IdP to IO (copy of *Acmelab Workshop Journey*, new IdP `io_paperless`) | DMv2 users not found (they live in Tulip, IO flow checks OIP Identity Store) → rolled back to `<tulip-idp-id>`, test flow + IdP deleted |
| Map `email`/`profile` scopes tenant-wide | Not done (would affect 6 apps); not needed with Tulip |
| Console **Themes/Brands** for login look | Theme published + linked to brand `default` — **no effect** on Tulip login (classic) → theme deleted, brand back to *Default theme* |
| Login look & feel | Lives in classic Tulip tenant `<tulip-tenant>` (`/<tulip-tenant>/login/ui/resources/theme/img/<brand>-logo.png`, `<brand>-background.png`, `/<tulip-tenant>/uic/api/v1/configuration`). Change via **UI styling (Classic)** Git repo — pending Thales confirmation (overlay vs replace, rollback) |

---

## 9. Open items / hardening

- [ ] Rotate `HOOK_SECRET` and the Paperless OIDC client secret whenever they may have been exposed (never paste them in chats/docs).
- [ ] Switch the Access web hook authentication from *No Authentication* to Basic/JWT.
- [ ] `DEBUG: "0"` once stable.
- [ ] Optional self-healing `ensure_orgs` (re-check group existence every login).
- [ ] autoshare: page through results if > 50 uploads arrive within one tick.
- [ ] Clean up unused: IO flow *Paperless – Groups Claim Hook*, scope `paperless`.
- [ ] Ask Thales: classic styling repo for tenant `<tulip-tenant>`; can DMv2 users live in the OIP Identity Store (for IO login)?

---

## 10. Rollback quick reference

| Change | Undo |
|---|---|
| Groups hook | Paperless-ngx client → OIDC config → clear *User Details Customization Hook* |
| Group sync | `PAPERLESS_SOCIAL_ACCOUNT_SYNC_GROUPS=false`, recreate webserver |
| Auto-provision / autoshare | `AUTO_PROVISION: "0"` / `AUTOSHARE: "0"`, restart claims-hook |
| IdP | Paperless-ngx client → Identity provider → `<tulip-idp-id>` |
