from __future__ import annotations

import base64
from email.parser import BytesParser
from email.policy import default as email_default_policy
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from http import HTTPStatus
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from io import BytesIO
from pathlib import Path
from typing import Any


HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "4173"))
DEFAULT_AUTH_DIR = os.environ.get("CLIPROXY_AUTH_DIR", "~/.cli-proxy-api")
MAX_BODY_BYTES = int(os.environ.get("MAX_BODY_MB", "512")) * 1024 * 1024
DEFAULT_ROW_LIMIT = int(os.environ.get("ROW_PREVIEW_LIMIT", "500"))
DEFAULT_ACCOUNT_LIMIT = int(os.environ.get("ACCOUNT_PROCESS_LIMIT", "500"))
CODEX_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
TOKEN_URL = "https://auth.openai.com/oauth/token"
CODEX_RESPONSES_URL = "https://chatgpt.com/backend-api/codex/responses"
CODEX_CHECK_MODEL = os.environ.get("CODEX_CHECK_MODEL", "gpt-5-codex")
PUBLIC_DIR = Path(__file__).parent / "public"

jobs_lock = threading.Lock()
jobs: dict[str, "Job"] = {}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def is_plain_object(value: Any) -> bool:
    return isinstance(value, dict)


def first_non_empty(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def resolve_home(value: str | None) -> str:
    raw = (value or DEFAULT_AUTH_DIR).strip() or DEFAULT_AUTH_DIR
    if raw == "~":
        return str(Path.home())
    if raw.startswith("~/"):
        return str(Path.home() / raw[2:])
    return raw


def sha256_prefix(value: Any, length: int = 8) -> str:
    return hashlib.sha256(str(value or "").encode()).hexdigest()[:length]


def sanitize_base_name(name: Any) -> str:
    raw = str(name or "converted-account")
    raw = re.sub(r"\.[^.]+$", "", raw)
    raw = re.sub(r'[\\/:*?"<>|]+', "-", raw)
    raw = re.sub(r"\s+", "-", raw)
    raw = re.sub(r"-+", "-", raw).strip("-").lower()
    return raw or "converted-account"


def normalize_plan_type(plan_type: Any) -> str:
    raw = str(plan_type or "").strip()
    if not raw:
        return ""
    return "-".join(part.lower() for part in re.split(r"[^a-zA-Z0-9]+", raw) if part)


def is_team_scoped_plan(plan: str) -> bool:
    return plan in {"team", "k12"}


def codex_credential_file_name(email: Any, plan_type: Any, account_id: Any) -> str:
    safe_email = sanitize_base_name(first_non_empty(email, "unknown"))
    plan = normalize_plan_type(plan_type)
    account_hash = sha256_prefix(account_id, 8) if account_id else ""
    if not plan:
        return f"codex-{safe_email}.json"
    if is_team_scoped_plan(plan) and account_hash:
        return f"codex-{account_hash}-{safe_email}-{plan}.json"
    return f"codex-{safe_email}-{plan}.json"


def unique_file_name(auth_dir: Path, base_name: str) -> str:
    stem = Path(base_name).stem
    suffix = Path(base_name).suffix
    candidate = base_name
    index = 2
    while (auth_dir / candidate).exists():
        candidate = f"{stem}-{index}{suffix}"
        index += 1
    return candidate


def strip_unavailable(value: Any) -> Any:
    if isinstance(value, list):
        items = [strip_unavailable(item) for item in value]
        items = [item for item in items if item is not None]
        return items or None
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            cleaned = strip_unavailable(item)
            if cleaned is not None:
                out[key] = cleaned
        return out or None
    if value is None or value == "":
        return None
    return value


def parse_jwt_payload(token: Any) -> dict[str, Any] | None:
    if not isinstance(token, str) or not token.strip():
        return None
    parts = token.split(".")
    if len(parts) < 2:
        return None
    try:
        padded = parts[1].replace("-", "+").replace("_", "/")
        padded += "=" * ((4 - len(padded) % 4) % 4)
        return json.loads(base64.b64decode(padded).decode())
    except Exception:
        return None


def openai_auth_section(payload: dict[str, Any] | None) -> dict[str, Any]:
    auth = payload.get("https://api.openai.com/auth") if isinstance(payload, dict) else None
    return auth if isinstance(auth, dict) else {}


def openai_profile_section(payload: dict[str, Any] | None) -> dict[str, Any]:
    profile = payload.get("https://api.openai.com/profile") if isinstance(payload, dict) else None
    return profile if isinstance(profile, dict) else {}


def normalize_flexible_timestamp(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)):
            seconds = value / 1000 if value > 1e11 else value
            return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return None
            try:
                numeric = float(raw)
                seconds = numeric / 1000 if numeric > 1e11 else numeric
                return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")
            except ValueError:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except Exception:
        return None
    return None


def timestamp_from_unix_seconds(value: Any) -> str | None:
    try:
        numeric = float(value)
        return datetime.fromtimestamp(numeric, timezone.utc).isoformat().replace("+00:00", "Z")
    except Exception:
        return None


def timestamp_from_now_plus_seconds(value: Any) -> str | None:
    try:
        seconds = float(value)
        return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")
    except Exception:
        return None


def is_expired(expired: Any) -> bool:
    normalized = normalize_flexible_timestamp(expired)
    if not normalized:
        return False
    parsed = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    return parsed <= datetime.now(timezone.utc)


def normalize_sub2api_platform(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"openai", "codex"}:
        return "codex"
    return ""


def get_sub2api_accounts(document: Any) -> list[Any] | None:
    if isinstance(document, dict) and isinstance(document.get("accounts"), list):
        return document["accounts"]
    if isinstance(document, dict) and isinstance(document.get("platform"), str) and isinstance(document.get("credentials"), dict):
        return [document]
    if isinstance(document, list) and any(isinstance(item, dict) and isinstance(item.get("platform"), str) and isinstance(item.get("credentials"), dict) for item in document):
        return document
    return None


def entry_label(account: Any, index: int) -> str:
    credentials = account.get("credentials", {}) if isinstance(account, dict) and isinstance(account.get("credentials"), dict) else {}
    extra = account.get("extra", {}) if isinstance(account, dict) and isinstance(account.get("extra"), dict) else {}
    return first_non_empty(account.get("name") if isinstance(account, dict) else None, extra.get("email"), credentials.get("email"), credentials.get("email_address"), f"accounts[{index}]") or f"accounts[{index}]"


def convert_sub2api_codex_account(account: Any, source_name: str, index: int) -> dict[str, Any]:
    if not isinstance(account, dict):
        raise ValueError("account 不是对象")
    account_type = str(account.get("type") or "oauth").strip().lower()
    if account_type and account_type != "oauth":
        raise ValueError(f"暂不支持 type={account.get('type')} 的 sub2api 账号")
    if normalize_sub2api_platform(account.get("platform")) != "codex":
        raise ValueError(f"暂不支持 platform={account.get('platform')} 的 sub2api 账号")
    credentials = account.get("credentials")
    if not isinstance(credentials, dict):
        raise ValueError("缺少 account.credentials 对象")

    access_token = first_non_empty(credentials.get("access_token"))
    refresh_token = first_non_empty(credentials.get("refresh_token"))
    id_token = first_non_empty(credentials.get("id_token"))
    if not access_token:
        raise ValueError("credentials.access_token 为空")
    if not id_token:
        raise ValueError("credentials.id_token 为空，无法生成 Codex CPA 文件")

    access_payload = parse_jwt_payload(access_token)
    id_payload = parse_jwt_payload(id_token)
    extra = account.get("extra") if isinstance(account.get("extra"), dict) else {}
    access_auth = openai_auth_section(access_payload)
    id_auth = openai_auth_section(id_payload)
    profile = openai_profile_section(access_payload)
    email = first_non_empty(extra.get("email"), credentials.get("email"), profile.get("email"), access_payload.get("email") if access_payload else None, id_payload.get("email") if id_payload else None)
    plan_type = first_non_empty(credentials.get("plan_type"), access_auth.get("chatgpt_plan_type"), id_auth.get("chatgpt_plan_type"))
    account_id = first_non_empty(credentials.get("chatgpt_account_id"), access_auth.get("chatgpt_account_id"), id_auth.get("chatgpt_account_id"))
    expired = first_non_empty(
        normalize_flexible_timestamp(credentials.get("expires_at")),
        timestamp_from_unix_seconds(access_payload.get("exp") if access_payload else None),
        timestamp_from_now_plus_seconds(credentials.get("expires_in")),
    )

    return {
        "type": "codex",
        "access_token": access_token,
        "id_token": id_token,
        "account_id": account_id,
        "email": email,
        "expired": expired,
        "last_refresh": normalize_flexible_timestamp(extra.get("last_refresh")),
        "plan_type": plan_type,
        "refresh_token": refresh_token or "",
        "_source_entry": entry_label(account, index),
        "_source_name": source_name,
    }


def normalize_cpa_codex_record(record: Any, source_name: str, index: int = 0) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise ValueError("文件不是 JSON 对象")
    account_type = str(record.get("type") or "codex").strip().lower()
    if account_type != "codex":
        raise ValueError(f"暂不支持 type={record.get('type') or ''} 的 CPA 账号")
    if not first_non_empty(record.get("access_token")):
        raise ValueError("缺少 access_token")
    if not first_non_empty(record.get("id_token")):
        raise ValueError("缺少 id_token")

    access_payload = parse_jwt_payload(record.get("access_token"))
    id_payload = parse_jwt_payload(record.get("id_token"))
    access_auth = openai_auth_section(access_payload)
    id_auth = openai_auth_section(id_payload)
    profile = openai_profile_section(access_payload)
    email = first_non_empty(record.get("email"), profile.get("email"), access_payload.get("email") if access_payload else None, id_payload.get("email") if id_payload else None)
    plan_type = first_non_empty(record.get("plan_type"), access_auth.get("chatgpt_plan_type"), id_auth.get("chatgpt_plan_type"))
    account_id = first_non_empty(record.get("account_id"), access_auth.get("chatgpt_account_id"), id_auth.get("chatgpt_account_id"))
    expired = first_non_empty(normalize_flexible_timestamp(record.get("expired")), timestamp_from_unix_seconds(access_payload.get("exp") if access_payload else None))

    out = dict(record)
    out.update({
        "type": "codex",
        "access_token": first_non_empty(record.get("access_token")),
        "refresh_token": record.get("refresh_token") if isinstance(record.get("refresh_token"), str) else "",
        "id_token": first_non_empty(record.get("id_token")),
        "account_id": account_id,
        "email": email,
        "expired": expired,
        "last_refresh": normalize_flexible_timestamp(record.get("last_refresh")),
        "plan_type": plan_type,
        "_source_entry": first_non_empty(record.get("label"), email, f"record[{index}]"),
        "_source_name": source_name,
    })
    return strip_unavailable(out)


def parse_account_limit(options: dict[str, Any]) -> int:
    raw = options.get("accountLimit", DEFAULT_ACCOUNT_LIMIT)
    if isinstance(raw, str) and raw.strip().lower() in {"", "default"}:
        return max(0, DEFAULT_ACCOUNT_LIMIT)
    if isinstance(raw, str) and raw.strip().lower() in {"0", "all", "unlimited", "none"}:
        return 0
    try:
        return max(0, int(raw))
    except Exception:
        return max(0, DEFAULT_ACCOUNT_LIMIT)


def parse_json_accounts(document: Any, source_name: str, limit: int = 0) -> tuple[list[dict[str, Any]], int]:
    sub2api_accounts = get_sub2api_accounts(document)
    if sub2api_accounts is not None:
        out = []
        accounts = sub2api_accounts[:limit] if limit else sub2api_accounts
        for index, account in enumerate(accounts):
            try:
                out.append({"ok": True, "sourceType": "sub2api", "cpa": convert_sub2api_codex_account(account, source_name, index)})
            except Exception as error:
                out.append({"ok": False, "sourceType": "sub2api", "label": entry_label(account, index), "error": str(error)})
        return out, max(0, len(sub2api_accounts) - len(accounts))
    if isinstance(document, list):
        out = []
        records = document[:limit] if limit else document
        for index, record in enumerate(records):
            try:
                out.append({"ok": True, "sourceType": "cpa", "cpa": normalize_cpa_codex_record(record, source_name, index)})
            except Exception as error:
                out.append({"ok": False, "sourceType": "cpa", "label": f"record[{index}]", "error": str(error)})
        return out, max(0, len(document) - len(records))
    return [{"ok": True, "sourceType": "cpa", "cpa": normalize_cpa_codex_record(document, source_name, 0)}], 0


def row_key_for_cpa(cpa: dict[str, Any]) -> str:
    return first_non_empty(cpa.get("account_id"), cpa.get("refresh_token"), cpa.get("access_token"), cpa.get("email"), json.dumps(cpa, sort_keys=True)) or ""


def fingerprint(cpa: dict[str, Any]) -> str:
    return sha256_prefix(row_key_for_cpa(cpa), 24)


def display_name(cpa: dict[str, Any]) -> str:
    return first_non_empty(cpa.get("email"), cpa.get("_source_entry"), "未命名账号") or "未命名账号"


def read_existing_fingerprints(auth_dir: Path) -> set[str]:
    result: set[str] = set()
    if not auth_dir.exists():
        return result
    for full in auth_dir.rglob("*.json"):
        try:
            record = json.loads(full.read_text())
            if str(record.get("type") or "").lower() == "codex" or record.get("access_token") or record.get("refresh_token"):
                result.add(fingerprint(record))
        except Exception:
            pass
    return result


def iter_uploaded_json_files(files: list[dict[str, Any]]):
    for file in files or []:
        name = str(file.get("name") or file.get("path") or "uploaded.json")
        raw = file.get("contentBytes")
        if not isinstance(raw, bytes):
            raw = base64.b64decode(str(file.get("contentBase64") or ""))
        if name.lower().endswith(".zip"):
            with zipfile.ZipFile(BytesIO(raw)) as archive:
                for info in archive.infolist():
                    if info.is_dir() or not info.filename.lower().endswith(".json"):
                        continue
                    yield {"name": f"{name}/{info.filename}", "text": archive.read(info).decode()}
        elif name.lower().endswith(".json"):
            yield {"name": name, "text": raw.decode()}


def decode_uploaded_files(files: list[dict[str, Any]]) -> list[dict[str, str]]:
    return list(iter_uploaded_json_files(files))
    return decoded


def stats_for_rows(rows: list[dict[str, Any]]) -> dict[str, int]:
    stats = {"total": len(rows), "importable": 0, "abnormal": 0, "exists": 0, "invalid": 0, "imported": 0}
    for row in rows:
        if row.get("status") in {"normal", "pending"}:
            stats["importable"] += 1
        if row.get("status") == "abnormal":
            stats["abnormal"] += 1
        if row.get("status") == "exists":
            stats["exists"] += 1
        if row.get("status") == "invalid":
            stats["invalid"] += 1
        if row.get("status") == "imported":
            stats["imported"] += 1
    return stats


@dataclass
class Job:
    id: str
    auth_dir: str
    state: str = "running"
    phase: str = "排队中"
    progress: int = 0
    total: int = 0
    current: str = ""
    notice: str = ""
    rows: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    cancel_requested: bool = False
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)

    def serialize(self, row_limit: int = DEFAULT_ROW_LIMIT) -> dict[str, Any]:
        visible_rows = self.rows[:max(0, row_limit)]
        return {
            "id": self.id,
            "state": self.state,
            "phase": self.phase,
            "progress": self.progress,
            "total": self.total,
            "current": self.current,
            "notice": self.notice,
            "selected": len([row for row in self.rows if row.get("selected")]),
            "stats": stats_for_rows(self.rows),
            "rows": [serialize_row(row) for row in visible_rows],
            "rowCount": len(self.rows),
            "rowLimit": row_limit,
            "error": self.error,
            "authDir": self.auth_dir,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }


def serialize_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key != "cpa"}


def make_row(cpa: dict[str, Any], source_name: str, source_type: str, status: str, message: str, existing: bool = False) -> dict[str, Any]:
    return {
        "id": fingerprint(cpa),
        "name": display_name(cpa),
        "provider": "Access Token",
        "fileName": source_name,
        "sourceType": source_type,
        "status": status,
        "message": message,
        "quota": None,
        "existing": existing,
        "selected": status in {"pending", "normal"},
        "cpa": cpa,
    }


def http_json_request(url: str, body: dict[str, Any] | urllib.parse.ParseResult | urllib.parse.ParseResultBytes | urllib.parse.ParseResult | urllib.parse.ParseResultBytes | Any, headers: dict[str, str], timeout: int = 30) -> tuple[int, str, dict[str, str]]:
    if isinstance(body, urllib.parse.ParseResult):
        raise TypeError("invalid body")
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode(errors="replace"), dict(resp.headers)
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace"), dict(error.headers)


def refresh_codex_tokens(cpa: dict[str, Any]) -> dict[str, Any]:
    refresh_token = first_non_empty(cpa.get("refresh_token"))
    if not refresh_token:
        if is_expired(cpa.get("expired")):
            raise ValueError("access_token 已过期，且没有 refresh_token 可刷新")
        return cpa

    form = urllib.parse.urlencode({
        "client_id": CODEX_CLIENT_ID,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "scope": "openid profile email",
    }).encode()
    req = urllib.request.Request(
        TOKEN_URL,
        data=form,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=35) as resp:
            text = resp.read().decode(errors="replace")
            data = json.loads(text)
    except urllib.error.HTTPError as error:
        text = error.read().decode(errors="replace")
        raise ValueError(f"API 返回错误 {error.code} {error.reason} [body_len:{len(text)}] [body:{text[:600]}]") from error

    id_payload = parse_jwt_payload(data.get("id_token"))
    auth = openai_auth_section(id_payload)
    out = dict(cpa)
    out.update(strip_unavailable({
        "type": "codex",
        "access_token": data.get("access_token") or cpa.get("access_token"),
        "refresh_token": data.get("refresh_token") or cpa.get("refresh_token"),
        "id_token": data.get("id_token") or cpa.get("id_token"),
        "account_id": first_non_empty(auth.get("chatgpt_account_id"), cpa.get("account_id")),
        "email": first_non_empty(id_payload.get("email") if id_payload else None, cpa.get("email")),
        "expired": timestamp_from_now_plus_seconds(data.get("expires_in")) if data.get("expires_in") else cpa.get("expired"),
        "last_refresh": now_iso(),
        "plan_type": first_non_empty(auth.get("chatgpt_plan_type"), cpa.get("plan_type")),
    }))
    return out


def quota_status_from_error(status: int, text: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(text)
    except Exception:
        payload = {}
    error = payload.get("error") if isinstance(payload.get("error"), dict) else payload
    error_type = str(error.get("type") or payload.get("type") or "").strip()
    if status == 429 and error_type == "usage_limit_reached":
        resets_at = error.get("resets_at")
        resets_in = error.get("resets_in_seconds")
        reset_at = None
        if isinstance(resets_at, (int, float)) and resets_at > 0:
            reset_at = timestamp_from_unix_seconds(resets_at)
        elif isinstance(resets_in, (int, float)) and resets_in > 0:
            reset_at = timestamp_from_now_plus_seconds(resets_in)
        return {
            "state": "exhausted",
            "reason": "usage_limit_reached",
            "resetAt": reset_at,
            "resetSeconds": resets_in,
            "message": error.get("message") or "账号额度已耗尽",
        }
    if status == 429:
        return {"state": "rate_limited", "reason": error_type or "rate_limit", "message": error.get("message") or text[:300]}
    return None


def check_codex_quota(cpa: dict[str, Any]) -> dict[str, Any]:
    token = first_non_empty(cpa.get("access_token"))
    if not token:
        raise ValueError("缺少 access_token，无法检查额度")
    payload = {
        "model": CODEX_CHECK_MODEL,
        "input": [{"role": "user", "content": "ping"}],
        "stream": False,
        "max_output_tokens": 1,
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "codex_cli_rs/0.114.0 (Mac OS 14.2.0; x86_64)",
    }
    status, text, _ = http_json_request(CODEX_RESPONSES_URL, payload, headers, timeout=45)
    quota = quota_status_from_error(status, text)
    if quota:
        return quota
    if 200 <= status < 300:
        return {"state": "available", "reason": "", "message": "额度可用"}
    if status in {401, 403}:
        raise ValueError(f"认证不可用 {status} [body_len:{len(text)}] [body:{text[:600]}]")
    if status >= 500:
        return {"state": "unknown", "reason": f"http_{status}", "message": f"额度接口暂不可用：HTTP {status}"}
    raise ValueError(f"额度检查失败 {status} [body_len:{len(text)}] [body:{text[:600]}]")


def detect_codex_account(cpa: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    refreshed = refresh_codex_tokens(cpa)
    quota = check_codex_quota(refreshed)
    return refreshed, quota


def import_rows(job: Job, ids: list[str], tags: str = "") -> dict[str, Any]:
    auth_dir = Path(job.auth_dir)
    auth_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    selected = set(ids or [])
    tag_list = [tag.strip() for tag in re.split(r"[\s,，]+", tags or "") if tag.strip()]
    imported = 0
    failures = []
    for row in job.rows:
        if row.get("id") not in selected:
            continue
        if row.get("status") not in {"normal", "pending"}:
            failures.append({"id": row.get("id"), "name": row.get("name"), "error": f"状态 {row.get('status')} 不可导入"})
            continue
        cpa = dict(row.get("cpa") or {})
        cpa.update({
            "type": "codex",
            "label": row.get("name"),
            "disabled": False,
            "imported_by": "cpa-accounts-manager",
            "imported_at": now_iso(),
        })
        if tag_list:
            cpa["tags"] = tag_list
        cpa = strip_unavailable(cpa)
        file_name = unique_file_name(auth_dir, codex_credential_file_name(cpa.get("email"), cpa.get("plan_type"), cpa.get("account_id")))
        full_path = auth_dir / file_name
        try:
            full_path.write_text(json.dumps(cpa, ensure_ascii=False, indent=2) + "\n")
            os.chmod(full_path, 0o600)
            row["status"] = "imported"
            row["message"] = f"已导入：{file_name}"
            row["selected"] = False
            row["importedPath"] = str(full_path)
            imported += 1
        except Exception as error:
            row["status"] = "abnormal"
            row["message"] = f"写入失败：{error}"
            failures.append({"id": row.get("id"), "name": row.get("name"), "error": str(error)})
    job.updated_at = now_iso()
    return {"imported": imported, "failures": failures}


def run_job(job: Job, files: list[dict[str, Any]], options: dict[str, Any]) -> None:
    try:
        job.phase = "解析文件"
        account_limit = parse_account_limit(options)
        processed_accounts = 0
        skipped_accounts = 0
        stopped_by_limit = False
        existing = read_existing_fingerprints(Path(job.auth_dir))
        seen: set[str] = set()

        for file in iter_uploaded_json_files(files):
            if job.cancel_requested:
                mark_job_cancelled(job)
                return
            try:
                parsed = json.loads(file["text"])
            except Exception as error:
                job.rows.append({
                    "id": sha256_prefix(f"{file['name']}:{error}", 24),
                    "name": Path(file["name"]).name,
                    "provider": "Access Token",
                    "fileName": file["name"],
                    "sourceType": "json",
                    "status": "invalid",
                    "message": f"JSON 解析失败：{error}",
                    "quota": None,
                    "selected": False,
                })
                continue

            remaining = max(0, account_limit - processed_accounts) if account_limit else 0
            if account_limit and remaining <= 0:
                stopped_by_limit = True
                break
            items, skipped = parse_json_accounts(parsed, file["name"], remaining)
            processed_accounts += len(items)
            skipped_accounts += skipped
            for item in items:
                if job.cancel_requested:
                    mark_job_cancelled(job)
                    return
                if not item.get("ok"):
                    job.rows.append({
                        "id": sha256_prefix(f"{file['name']}:{item.get('label')}:{item.get('error')}", 24),
                        "name": item.get("label") or file["name"],
                        "provider": "Access Token",
                        "fileName": file["name"],
                        "sourceType": item.get("sourceType"),
                        "status": "invalid",
                        "message": item.get("error"),
                        "quota": None,
                        "selected": False,
                    })
                    continue
                cpa = item["cpa"]
                row_id = fingerprint(cpa)
                if row_id in seen or row_id in existing:
                    job.rows.append(make_row(
                        cpa,
                        file["name"],
                        item["sourceType"],
                        "exists",
                        "本次导入中重复" if row_id in seen else "cliproxyapi auth 目录中已存在",
                        True,
                    ))
                    continue
                seen.add(row_id)
                job.rows.append(make_row(cpa, file["name"], item["sourceType"], "checking" if options.get("detect") else "pending", "等待检测" if options.get("detect") else "未检测，可导入"))
            job.total = len(job.rows)
            if account_limit and processed_accounts >= account_limit:
                stopped_by_limit = True
                break
            job.updated_at = now_iso()

        if stopped_by_limit:
            skipped_text = f"，当前文件内跳过 {skipped_accounts} 个账号" if skipped_accounts else ""
            job.notice = f"已按上限处理前 {account_limit} 个账号{skipped_text}，后续账号未处理"

        if not job.rows:
            job.state = "done"
            job.phase = "完成"
            job.error = "没有找到可解析的 JSON 账号"
            return

        if options.get("detect"):
            job.phase = "检测账号与额度"
            for row in job.rows:
                if job.cancel_requested:
                    mark_job_cancelled(job)
                    return
                if row.get("status") != "checking":
                    continue
                job.current = row["name"]
                row["message"] = "正在刷新 token 并检查 Codex 额度"
                job.updated_at = now_iso()
                try:
                    detected, quota = detect_codex_account(row["cpa"])
                    row["cpa"] = detected
                    row["quota"] = quota
                    row["name"] = display_name(detected)
                    if quota.get("state") == "exhausted":
                        row["status"] = "abnormal"
                        row["message"] = f"账号可登录，但额度已耗尽；恢复时间：{quota.get('resetAt') or '未知'}"
                        row["selected"] = False
                    elif quota.get("state") == "available":
                        row["status"] = "normal"
                        row["message"] = "账号可用，额度可用"
                        row["selected"] = True
                    else:
                        row["status"] = "normal"
                        row["message"] = quota.get("message") or "账号可用，额度状态未知"
                        row["selected"] = True
                except Exception as error:
                    row["status"] = "abnormal"
                    row["message"] = str(error) or "检测失败"
                    row["selected"] = False
                job.progress += 1
                job.updated_at = now_iso()
        else:
            job.progress = len(job.rows)

        if options.get("sync"):
            if job.cancel_requested:
                mark_job_cancelled(job)
                return
            job.phase = "同步到 API 服务"
            job.current = "写入 CLIProxyAPI auth 目录"
            ids = [row["id"] for row in job.rows if row.get("status") in {"normal", "pending"}]
            import_rows(job, ids, options.get("tags") or "")

        job.phase = "等待选择"
        job.state = "done"
        job.current = ""
        job.updated_at = now_iso()
    except Exception as error:
        job.state = "failed"
        job.phase = "失败"
        job.error = str(error)
        job.updated_at = now_iso()


def mark_job_cancelled(job: Job) -> None:
    for row in job.rows:
        if row.get("status") == "checking":
            row["status"] = "pending"
            row["message"] = "解析已停止，未检测"
            row["selected"] = False
    job.state = "cancelled"
    job.phase = "已停止"
    job.current = ""
    job.updated_at = now_iso()


class Handler(SimpleHTTPRequestHandler):
    server_version = "CPAAccountsManager/0.2"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self) -> Any:
        length = int(self.headers.get("Content-Length") or "0")
        if length > MAX_BODY_BYTES:
            raise ValueError(f"请求体超过限制 {MAX_BODY_BYTES} bytes")
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode() or "{}")

    def read_multipart_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length > MAX_BODY_BYTES:
            raise ValueError(f"请求体超过限制 {MAX_BODY_BYTES} bytes")
        content_type = self.headers.get("Content-Type") or ""
        raw = self.rfile.read(length) if length else b""
        message = BytesParser(policy=email_default_policy).parsebytes(
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode() + raw
        )
        files = []
        options: dict[str, Any] = {}
        if not message.is_multipart():
            raise ValueError("multipart 请求格式不正确")
        for part in message.iter_parts():
            disposition = part.get_content_disposition()
            if disposition != "form-data":
                continue
            field_name = part.get_param("name", header="content-disposition")
            file_name = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            if field_name == "options":
                options = json.loads(payload.decode() or "{}")
            elif field_name == "files" and file_name:
                files.append({
                    "name": file_name,
                    "type": part.get_content_type(),
                    "size": len(payload),
                    "contentBytes": payload,
                })
        return {"files": files, "options": options}

    def read_job_body(self) -> dict[str, Any]:
        content_type = self.headers.get("Content-Type") or ""
        if content_type.lower().startswith("multipart/form-data"):
            return self.read_multipart_body()
        body = self.read_json_body()
        return body if isinstance(body, dict) else {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/config":
            auth_dir = Path(resolve_home(DEFAULT_AUTH_DIR))
            count = len(list(auth_dir.glob("*.json"))) if auth_dir.exists() else 0
            self.send_json(200, {"authDir": str(auth_dir), "exists": auth_dir.exists(), "fileCount": count, "accountLimit": DEFAULT_ACCOUNT_LIMIT})
            return
        match = re.fullmatch(r"/api/jobs/([^/]+)", parsed.path)
        if match:
            with jobs_lock:
                job = jobs.get(match.group(1))
                payload = job.serialize() if job else None
            if not payload:
                self.send_json(404, {"error": "job not found"})
            else:
                self.send_json(200, payload)
            return
        self.serve_static(parsed.path)

    def do_HEAD(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/"):
            self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
            self.end_headers()
            return
        self.serve_static(parsed.path, head_only=True)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == "/api/jobs":
                body = self.read_job_body()
                auth_dir = resolve_home(((body.get("options") or {}).get("authDir")) if isinstance(body, dict) else None)
                job_id = sha256_prefix(f"{time.time()}:{os.urandom(8).hex()}", 12)
                job = Job(id=job_id, auth_dir=auth_dir)
                with jobs_lock:
                    jobs[job_id] = job
                thread = threading.Thread(target=run_job, args=(job, body.get("files") or [], body.get("options") or {}), daemon=True)
                thread.start()
                self.send_json(202, {"id": job_id})
                return

            select_match = re.fullmatch(r"/api/jobs/([^/]+)/select", parsed.path)
            if select_match:
                body = self.read_json_body()
                with jobs_lock:
                    job = jobs.get(select_match.group(1))
                    if not job:
                        self.send_json(404, {"error": "job not found"})
                        return
                    mode = body.get("mode")
                    for row in job.rows:
                        if mode == "all":
                            row["selected"] = row.get("status") not in {"invalid", "abnormal", "exists", "imported", "checking"}
                        elif mode == "normal":
                            row["selected"] = row.get("status") == "normal"
                        elif mode == "none":
                            row["selected"] = False
                    job.updated_at = now_iso()
                    payload = job.serialize()
                self.send_json(200, payload)
                return

            import_match = re.fullmatch(r"/api/jobs/([^/]+)/import", parsed.path)
            if import_match:
                body = self.read_json_body()
                with jobs_lock:
                    job = jobs.get(import_match.group(1))
                    if not job:
                        self.send_json(404, {"error": "job not found"})
                        return
                    ids = body.get("ids") or []
                    if body.get("mode") == "selected":
                        ids = [row["id"] for row in job.rows if row.get("selected")]
                    result = import_rows(job, ids, body.get("tags") or "")
                    payload = {**result, "job": job.serialize()}
                self.send_json(200, payload)
                return

            row_select_match = re.fullmatch(r"/api/jobs/([^/]+)/rows/([^/]+)/select", parsed.path)
            if row_select_match:
                body = self.read_json_body()
                with jobs_lock:
                    job = jobs.get(row_select_match.group(1))
                    if not job:
                        self.send_json(404, {"error": "job not found"})
                        return
                    row_id = urllib.parse.unquote(row_select_match.group(2))
                    changed = False
                    for row in job.rows:
                        if row.get("id") != row_id:
                            continue
                        if row.get("status") not in {"invalid", "abnormal", "exists", "imported", "checking"}:
                            row["selected"] = bool(body.get("selected"))
                            changed = True
                        break
                    if not changed:
                        self.send_json(404, {"error": "row not selectable"})
                        return
                    job.updated_at = now_iso()
                    payload = job.serialize()
                self.send_json(200, payload)
                return

            cancel_match = re.fullmatch(r"/api/jobs/([^/]+)/cancel", parsed.path)
            if cancel_match:
                with jobs_lock:
                    job = jobs.get(cancel_match.group(1))
                    if not job:
                        self.send_json(404, {"error": "job not found"})
                        return
                    if job.state == "running":
                        job.cancel_requested = True
                        job.phase = "正在停止"
                        job.updated_at = now_iso()
                    payload = job.serialize()
                self.send_json(200, payload)
                return

            self.send_json(404, {"error": "not found"})
        except Exception as error:
            self.send_json(500, {"error": str(error)})

    def serve_static(self, request_path: str, head_only: bool = False) -> None:
        relative = "index.html" if request_path == "/" else request_path.lstrip("/")
        full = (PUBLIC_DIR / relative).resolve()
        if PUBLIC_DIR.resolve() not in [full, *full.parents]:
            self.send_json(403, {"error": "forbidden"})
            return
        if not full.exists() or not full.is_file():
            self.send_json(404, {"error": "not found"})
            return
        content_types = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
        data = full.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_types.get(full.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if not head_only:
            self.wfile.write(data)


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"CPA accounts manager listening on http://{HOST}:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
