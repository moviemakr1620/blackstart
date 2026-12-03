from __future__ import annotations

from typing import Any

import httpx

from app.redact import redact
from app.tlsutil import TLSVerificationError, explain_tls_error, is_http_url, is_tls_error, uses_tls


class SynologyAdapter:
    """DSM 6/7 WebAPI: auth, shutdown (including SHA cluster), Docker."""

    def __init__(
        self,
        address: str,
        port: int = 5001,
        username: str = "",
        password: str = "",
        otp: str = "",
        verify_tls: Any = True,
        use_https: bool = True,
        timeout: float = 20.0,
    ) -> None:
        if is_http_url(address):
            use_https = False
        scheme = "https" if use_https else "http"
        if address.startswith("http"):
            self.base = address.rstrip("/")
        else:
            self.base = f"{scheme}://{address}:{port or (5001 if use_https else 5000)}"
        self.username = username
        self.password = password
        self.otp = otp
        self.verify = verify_tls if uses_tls(self.base, use_https) else False
        self.timeout = timeout
        self._sid = ""

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        """Call the DSM WebAPI with a form POST so passwords and session ids never
        appear in URLs (and so never in proxy logs or error messages)."""
        url = f"{self.base}{path}"
        async with httpx.AsyncClient(timeout=self.timeout, verify=self.verify) as client:
            try:
                resp = await client.post(url, data={k: str(v) for k, v in params.items()})
            except httpx.HTTPError as exc:
                if is_tls_error(exc):
                    raise TLSVerificationError(explain_tls_error(exc, address=self.base, verify=self.verify)) from None
                raise RuntimeError(f"Synology {path}: {type(exc).__name__}: {redact(str(exc))}") from None
            if resp.status_code >= 400:
                raise RuntimeError(f"Synology {path} answered HTTP {resp.status_code}")
            data = resp.json()
            # DSM marks failures with success=false; the error object is usually
            # present but not always, and a bare failure must not read as success.
            if isinstance(data, dict) and data.get("success") is False:
                raise RuntimeError(f"Synology API error: {data.get('error') or 'unknown'}")
            return data

    async def login(self) -> str:
        params = {
            "api": "SYNO.API.Auth",
            "version": "6",
            "method": "login",
            "account": self.username,
            "passwd": self.password,
            "session": "Blackstart",
            "format": "sid",
        }
        if self.otp:
            params["otp_code"] = self.otp
        try:
            data = await self._get("/webapi/auth.cgi", params)
        except Exception:
            params["version"] = "3"
            data = await self._get("/webapi/auth.cgi", params)
        sid = (data.get("data") or {}).get("sid")
        if not sid:
            raise RuntimeError(f"Synology login failed (error {data.get('error')})")
        self._sid = sid
        return sid

    async def logout(self) -> None:
        if not self._sid:
            return
        try:
            await self._get(
                "/webapi/auth.cgi",
                {
                    "api": "SYNO.API.Auth",
                    "version": "1",
                    "method": "logout",
                    "session": "Blackstart",
                    "_sid": self._sid,
                },
            )
        except Exception:
            pass
        self._sid = ""

    async def _entry(self, api: str, method: str, version: int = 1, **extra: Any) -> dict[str, Any]:
        params = {"api": api, "version": str(version), "method": method, "_sid": self._sid, **extra}
        return await self._get("/webapi/entry.cgi", params)

    async def ha_info(self) -> dict[str, Any]:
        """Best-effort SHA/HA detection. Returns {"ha": False} if not a cluster.

        A DSM that answers an HA API but says HA is not set up (the package is
        installed on a single box) is not a cluster. When the payload names a
        role (active/passive) or a cluster state (normal, degraded, split-brain)
        they are passed through as ``role`` and ``state`` for display.
        """
        await self.login()
        try:
            for api, method, version in (
                ("SYNO.Core.HA", "get", 1),
                ("SYNO.Core.HA", "status", 1),
                ("SYNO.HA.Cluster", "get", 1),
                ("SYNO.HA.Cluster", "status", 1),
                ("SYNO.SHA.Cluster", "get", 1),
            ):
                try:
                    data = await self._entry(api, method, version)
                except Exception:
                    continue
                payload = data.get("data") if isinstance(data, dict) else None
                if not payload and not (isinstance(data, dict) and data.get("success")):
                    continue
                if isinstance(payload, dict) and ha_payload_says_standalone(payload):
                    return {"ha": False, "api": api}
                out: dict[str, Any] = {"ha": True, "api": api, "info": payload or data}
                if isinstance(payload, dict):
                    out.update(ha_role_and_state(payload))
                return out
            return {"ha": False}
        finally:
            await self.logout()

    async def ping(self) -> dict[str, Any]:
        info: dict[str, Any] = {}
        await self.login()
        try:
            data = await self._entry("SYNO.Core.System", "info", 1)
            info = data.get("data") or data
        finally:
            await self.logout()
        ha = await self.ha_info()
        info["ha"] = bool(ha.get("ha"))
        info["ha_detail"] = ha
        return info

    async def shutdown(self) -> Any:
        """Standalone DSM shutdown of whatever host this adapter points at."""
        await self.login()
        try:
            return await self._entry("SYNO.Core.System", "shutdown", 1)
        finally:
            await self.logout()

    async def shutdown_cluster(self, fallback_standalone: bool = True) -> dict[str, Any]:
        """
        Prefer SHA cluster shutdown so the passive node does not take over.

        With ``fallback_standalone`` (the default) a plain DSM shutdown of this
        address is the last attempt. The executor turns that off so it can shut
        the passive node first and the active one last when no HA API answers,
        because shutting the active node alone triggers a failover.
        """
        await self.login()
        attempts: list[tuple[str, str, int]] = [
            ("SYNO.HA.Cluster", "shutdown", 1),
            ("SYNO.HA.Cluster", "poweroff", 1),
            ("SYNO.Core.HA", "shutdown", 1),
            ("SYNO.Core.HA", "shutdown_cluster", 1),
            ("SYNO.SHA.Cluster", "shutdown", 1),
        ]
        if fallback_standalone:
            attempts.append(("SYNO.Core.System", "shutdown", 1))
        last_error = "no HA shutdown method succeeded"
        try:
            for api, method, version in attempts:
                try:
                    data = await self._entry(api, method, version)
                    return {"ok": True, "api": api, "method": method, "data": data}
                except Exception as exc:  # noqa: BLE001
                    last_error = f"{api}.{method}: {exc}"
                    continue
        finally:
            await self.logout()
        raise RuntimeError(last_error)

    async def reboot(self) -> Any:
        await self.login()
        try:
            return await self._entry("SYNO.Core.System", "reboot", 1)
        finally:
            await self.logout()

    async def list_containers(self) -> list[dict[str, Any]]:
        await self.login()
        try:
            try:
                data = await self._entry("SYNO.Docker.Container", "list", 1, limit=-1, offset=0)
                containers = (data.get("data") or {}).get("containers") or data.get("data") or []
                if isinstance(containers, list):
                    return containers
            except Exception:
                pass
            return []
        finally:
            await self.logout()

    async def container(self, name: str, method: str) -> Any:
        await self.login()
        try:
            return await self._entry("SYNO.Docker.Container", method, 1, name=name)
        finally:
            await self.logout()

    async def discover(self) -> list[dict[str, Any]]:
        ha = await self.ha_info()
        label = "Synology HA cluster" if ha.get("ha") else "Synology DSM"
        items: list[dict[str, Any]] = [
            {
                "kind": "nas",
                "name": label,
                "external_id": "dsm",
                "extra": {"ha": bool(ha.get("ha"))},
                "last_status": "ha" if ha.get("ha") else "unknown",
            }
        ]
        try:
            for c in await self.list_containers():
                name = str(c.get("name") or c.get("id") or "")
                if not name:
                    continue
                items.append(
                    {
                        "kind": "container",
                        "name": name,
                        "external_id": name,
                        "extra": {"status": c.get("status") or c.get("State")},
                        "last_status": str(c.get("status") or c.get("State") or "unknown"),
                    }
                )
        except Exception:
            pass
        return items


_FALSE_FLAGS = ("is_ha", "ha_enabled", "enabled", "is_cluster", "cluster_enabled", "ha")
_STANDALONE_WORDS = {"standalone", "not_ha", "none", "single", "disabled", "unconfigured", "not_configured"}


def _lower(value: Any) -> str:
    return str(value).strip().lower().replace("-", "_").replace(" ", "_") if value is not None else ""


def ha_payload_says_standalone(payload: dict[str, Any]) -> bool:
    """True when an HA API answered but reports that no cluster is set up."""
    for key in _FALSE_FLAGS:
        if key in payload and payload[key] in (False, 0, "false", "0", "no"):
            return True
    for key in ("status", "state", "mode", "role", "cluster_status"):
        if _lower(payload.get(key)) in _STANDALONE_WORDS:
            return True
    return False


def ha_role_and_state(payload: dict[str, Any]) -> dict[str, Any]:
    """Pull a role (active/passive) and a cluster state out of an HA payload."""
    out: dict[str, Any] = {}
    for key in ("role", "local_role", "server_role", "node_role"):
        role = _lower(payload.get(key))
        if role in {"active", "passive"}:
            out["role"] = role
            break
    for key in ("status", "state", "cluster_status", "health"):
        raw = _lower(payload.get(key))
        if not raw:
            continue
        if "split" in raw:
            out["state"] = "split_brain"
        elif raw in {"normal", "healthy", "ok", "good"}:
            out["state"] = "normal"
        elif raw in {"degraded", "warning", "abnormal", "failover", "passive_offline", "not_ready"}:
            out["state"] = "degraded"
        else:
            out["state"] = raw
        break
    if payload.get("split_brain") in (True, 1, "true"):
        out["state"] = "split_brain"
    return out
