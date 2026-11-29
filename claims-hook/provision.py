"""
Auto-provision a Paperless-ngx "space" for each DMv2 organization.

For every org <Org> this creates (idempotently, only what is missing):
  group   <Org>-Read    permissions cloned from TEMPLATE_READ   (view only)
  group   <Org>-Write   permissions cloned from TEMPLATE_WRITE  (view + add/change/delete)
  tag     <Org>         object perms: view = Read+Write, change = Write
  storage path <Org>    -> "<Org>/{{ created_year }}/{{ title }}", same object perms
  workflow "<Org> - access (Read/Write)"
      triggers: consumed from */<org>/*  OR  document added with tag <Org>
      action:   assign tag + storage path; view = Read+Write, change = Write

Migration: the legacy flat group/tag/workflow ("<Org>", "<Org> - share with org") are left in
place, except that the legacy workflow is DISABLED so it stops granting change to the flat group.

Never raises into the hook.
"""
import json, os, sys, urllib.request, urllib.parse, threading

PL_URL   = os.environ.get("PAPERLESS_API", "http://127.0.0.1:8000").rstrip("/")
PL_HOST  = os.environ.get("PAPERLESS_HOST", "localhost")   # must be in Paperless ALLOWED_HOSTS
PL_TOKEN = os.environ.get("PAPERLESS_TOKEN", "")
TEMPLATE_READ  = os.environ.get("TEMPLATE_READ", "Template-Read")     # e.g. Stark-Read
TEMPLATE_WRITE = os.environ.get("TEMPLATE_WRITE", "Template-Write")   # e.g. Stark-Write
TIMEOUT  = float(os.environ.get("PAPERLESS_TIMEOUT", "4"))
ENABLED  = os.environ.get("AUTO_PROVISION", "1") == "1" and bool(PL_TOKEN)

READ_SUFFIX  = "-Read"
WRITE_SUFFIX = "-Write"

_done = set()            # orgs fully provisioned in this process
_lock = threading.Lock()


def _log(*a):
    print(*a, file=sys.stderr, flush=True)


def _req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(PL_URL + path, data=data, method=method, headers={
        "Authorization": f"Token {PL_TOKEN}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Host": PL_HOST})
    with urllib.request.urlopen(r, timeout=TIMEOUT) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


def _find(endpoint, name):
    res = _req("GET", f"/api/{endpoint}/?name__iexact={urllib.parse.quote(name)}")
    items = (res or {}).get("results", [])
    return items[0] if items else None


def _perms(rid, wid):
    """Read and Write can view; only Write can change."""
    return {"view": {"users": [], "groups": [rid, wid]},
            "change": {"users": [], "groups": [wid]}}


def _ensure_group(name, template):
    g = _find("groups", name)
    if g:
        return g["id"]
    tpl = _find("groups", template)
    if not tpl:
        raise RuntimeError(f"template group '{template}' not found in Paperless")
    perms = tpl.get("permissions", [])
    g = _req("POST", "/api/groups/", {"name": name, "permissions": perms})
    _log(f"PROVISION group '{name}' created (id {g['id']}, {len(perms)} perms from '{template}')")
    return g["id"]


def _ensure_tag(name, rid, wid):
    t = _find("tags", name)
    if t:
        # migrate legacy tag (perms pointed at the flat group)
        _req("PATCH", f"/api/tags/{t['id']}/", {"set_permissions": _perms(rid, wid)})
        return t["id"]
    t = _req("POST", "/api/tags/", {"name": name, "matching_algorithm": 0,
                                     "set_permissions": _perms(rid, wid)})
    _log(f"PROVISION tag '{name}' created (id {t['id']})")
    return t["id"]


def _ensure_storage_path(name, rid, wid):
    s = _find("storage_paths", name)
    if s:
        _req("PATCH", f"/api/storage_paths/{s['id']}/", {"set_permissions": _perms(rid, wid)})
        return s["id"]
    s = _req("POST", "/api/storage_paths/", {
        "name": name, "path": f"{name}/{{{{ created_year }}}}/{{{{ title }}}}",
        "matching_algorithm": 0, "set_permissions": _perms(rid, wid)})
    _log(f"PROVISION storage path '{name}' created (id {s['id']})")
    return s["id"]


def _ensure_workflow(name, rid, wid, tag_id, sp_id):
    wf_name = f"{name} - access (Read/Write)"
    legacy = f"{name} - share with org"
    res = _req("GET", "/api/workflows/?page_size=100")
    existing = (res or {}).get("results", [])
    for w in existing:
        if w.get("name") == legacy and w.get("enabled"):
            _req("PATCH", f"/api/workflows/{w['id']}/", {"enabled": False})
            _log(f"PROVISION legacy workflow '{legacy}' disabled")
    if any(w.get("name") == wf_name for w in existing):
        return
    slug = name.lower().replace(" ", "-")
    _req("POST", "/api/workflows/", {
        "name": wf_name, "order": 0, "enabled": True,
        "triggers": [
            {"type": 1, "sources": [1, 2, 3], "filter_path": f"*/{slug}/*"},   # consumption started
            {"type": 2, "sources": [1, 2, 3], "filter_has_tags": [tag_id]},   # document added
        ],
        "actions": [{"type": 1, "assign_tags": [tag_id], "assign_storage_path": sp_id,
                     "assign_view_groups": [rid, wid], "assign_change_groups": [wid]}]})
    _log(f"PROVISION workflow '{wf_name}' created")


def ensure_orgs(names):
    """Make sure every org in `names` has its Paperless space. Safe to call on every login."""
    if not ENABLED:
        return
    for name in names:
        if name in _done:
            continue
        with _lock:
            if name in _done:
                continue
            try:
                rid = _ensure_group(f"{name}{READ_SUFFIX}", TEMPLATE_READ)
                wid = _ensure_group(f"{name}{WRITE_SUFFIX}", TEMPLATE_WRITE)
                tag_id = _ensure_tag(name, rid, wid)
                sp_id = _ensure_storage_path(name, rid, wid)
                _ensure_workflow(name, rid, wid, tag_id, sp_id)
                _done.add(name)
            except Exception as e:
                # Never block the login; retry on the next login
                _log(f"PROVISION FAILED for '{name}': {e!r}")
