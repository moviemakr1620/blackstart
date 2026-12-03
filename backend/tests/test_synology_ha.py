"""Synology High Availability (SHA): detection, shutdown order, dry run.

Every DSM call is mocked; nothing here talks to a real NAS.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

import app.adapters.synology as synology
import app.engine.executor as executor
from app.adapters.synology import SynologyAdapter, ha_payload_says_standalone, ha_role_and_state
from app.engine.executor import ActionError, execute_action, synology_shutdown_plan
from app.models import Host

AUTH_OK = {"success": True, "data": {"sid": "sid-123"}}
NO_API = {"success": False, "error": {"code": 102}}
HA_APIS = ("SYNO.Core.HA", "SYNO.HA.Cluster", "SYNO.SHA.Cluster")


def fake_dsm(monkeypatch: pytest.MonkeyPatch, answers: dict[tuple[str, str], Any]) -> list[tuple[str, str]]:
    """Patch SynologyAdapter._get with canned DSM answers keyed by (api, method)."""
    calls: list[tuple[str, str]] = []

    async def _get(self: SynologyAdapter, path: str, params: dict[str, Any]) -> dict[str, Any]:
        key = (str(params.get("api")), str(params.get("method")))
        calls.append(key)
        if key[0] == "SYNO.API.Auth":
            return AUTH_OK
        answer = answers.get(key, NO_API)
        if isinstance(answer, Exception):
            raise answer
        if answer.get("success") is False:
            raise RuntimeError(f"Synology API error: {answer.get('error')}")
        return answer

    monkeypatch.setattr(SynologyAdapter, "_get", _get)
    return calls


# --- detection --------------------------------------------------------------


async def test_ha_active_node(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(
        monkeypatch,
        {("SYNO.Core.HA", "get"): {"success": True, "data": {"enabled": True, "role": "active", "status": "normal"}}},
    )
    info = await SynologyAdapter("192.0.2.20").ha_info()
    assert info["ha"] is True
    assert info["role"] == "active"
    assert info["state"] == "normal"


async def test_ha_passive_node(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(
        monkeypatch,
        {("SYNO.HA.Cluster", "get"): {"success": True, "data": {"local_role": "Passive", "cluster_status": "Normal"}}},
    )
    info = await SynologyAdapter("192.0.2.21").ha_info()
    assert info["ha"] is True
    assert info["api"] == "SYNO.HA.Cluster"
    assert info["role"] == "passive"


async def test_ha_split_brain(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(
        monkeypatch,
        {("SYNO.Core.HA", "status"): {"success": True, "data": {"role": "active", "status": "split-brain"}}},
    )
    info = await SynologyAdapter("192.0.2.20").ha_info()
    assert info["ha"] is True
    assert info["state"] == "split_brain"


async def test_ha_degraded(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(
        monkeypatch,
        {("SYNO.SHA.Cluster", "get"): {"success": True, "data": {"role": "active", "status": "degraded"}}},
    )
    info = await SynologyAdapter("192.0.2.20").ha_info()
    assert info["ha"] is True
    assert info["state"] == "degraded"


async def test_single_box_is_not_ha(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_dsm(monkeypatch, {})  # every HA API answers "API does not exist"
    info = await SynologyAdapter("192.0.2.30").ha_info()
    assert info == {"ha": False}
    assert {api for api, _ in calls if api != "SYNO.API.Auth"} == set(HA_APIS)


async def test_ha_package_installed_but_not_configured_is_not_ha(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(monkeypatch, {("SYNO.Core.HA", "get"): {"success": True, "data": {"enabled": False}}})
    info = await SynologyAdapter("192.0.2.30").ha_info()
    assert info["ha"] is False


def test_payload_helpers() -> None:
    assert ha_payload_says_standalone({"status": "standalone"})
    assert ha_payload_says_standalone({"is_ha": False})
    assert not ha_payload_says_standalone({"role": "active", "status": "normal"})
    assert ha_role_and_state({"split_brain": True})["state"] == "split_brain"
    assert ha_role_and_state({"server_role": "ACTIVE"})["role"] == "active"


async def test_bare_failure_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """success=false without an error object must not read as success."""
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": False})

    monkeypatch.setattr(
        synology.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), timeout=kw.get("timeout"))
    )
    with pytest.raises(RuntimeError, match="Synology API error"):
        await SynologyAdapter("192.0.2.20", use_https=False)._get("/webapi/entry.cgi", {"api": "x"})


# --- adapter cluster shutdown ------------------------------------------------


async def test_cluster_shutdown_uses_ha_api(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_dsm(monkeypatch, {("SYNO.HA.Cluster", "shutdown"): {"success": True}})
    out = await SynologyAdapter("192.0.2.20").shutdown_cluster()
    assert out["api"] == "SYNO.HA.Cluster"
    assert ("SYNO.Core.System", "shutdown") not in calls


async def test_cluster_shutdown_without_fallback_never_shuts_active_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_dsm(monkeypatch, {("SYNO.Core.System", "shutdown"): {"success": True}})
    with pytest.raises(RuntimeError):
        await SynologyAdapter("192.0.2.20").shutdown_cluster(fallback_standalone=False)
    assert ("SYNO.Core.System", "shutdown") not in calls


async def test_cluster_shutdown_default_keeps_standalone_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(monkeypatch, {("SYNO.Core.System", "shutdown"): {"success": True}})
    out = await SynologyAdapter("192.0.2.20").shutdown_cluster()
    assert out["api"] == "SYNO.Core.System"


# --- executor: order, failures, dry run --------------------------------------


class FakeSyn:
    def __init__(self, log: list[tuple[str, str]], address: str, fail: set[str]) -> None:
        self.log, self.address, self.fail = log, address, fail

    async def shutdown_cluster(self, fallback_standalone: bool = True) -> dict[str, Any]:
        assert fallback_standalone is False, "executor must not let the adapter shut the active node alone"
        self.log.append(("cluster", self.address))
        if "cluster" in self.fail:
            raise RuntimeError("no HA shutdown method succeeded")
        return {"ok": True, "api": "SYNO.HA.Cluster"}

    async def shutdown(self) -> dict[str, Any]:
        self.log.append(("shutdown", self.address))
        if self.address in self.fail:
            raise RuntimeError("unreachable")
        return {"success": True}


def patch_synology(monkeypatch: pytest.MonkeyPatch, fail: set[str] | None = None) -> list[tuple[str, str]]:
    log: list[tuple[str, str]] = []

    def factory(host: Host, address: str | None = None) -> FakeSyn:
        return FakeSyn(log, address or host.address, fail or set())

    monkeypatch.setattr(executor, "synology_from", factory)
    return log


def nas(extra: dict[str, Any]) -> Host:
    return Host(name="NAS", kind="synology", address="192.0.2.20", port=5001, extra_json=json.dumps(extra))


async def run(host: Host, atype: str = "synology_shutdown", **kw: Any) -> dict[str, Any]:
    opts = {"dry_run": False, "live": True, "protect_critical": False, **kw}
    return await execute_action(None, {"type": atype}, target=None, host=host, **opts)  # type: ignore[arg-type]


async def test_ha_cluster_api_first_then_passive_never_active_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    out = await run(nas({"ha": True, "passive_address": "192.0.2.22"}))
    assert log == [("cluster", "192.0.2.20"), ("shutdown", "192.0.2.22")]
    assert out["ha"] is True


async def test_ha_without_cluster_api_shuts_passive_before_active(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch, fail={"cluster"})
    await run(nas({"ha": True, "passive_address": "192.0.2.22", "node_a": "192.0.2.21"}))
    assert log == [
        ("cluster", "192.0.2.20"),
        ("shutdown", "192.0.2.22"),
        ("shutdown", "192.0.2.21"),
        ("shutdown", "192.0.2.20"),
    ]


async def test_ha_shutdown_fails_loudly_when_nothing_shut_down(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_synology(monkeypatch, fail={"cluster", "192.0.2.20", "192.0.2.22"})
    with pytest.raises(ActionError, match="every node"):
        await run(nas({"ha": True, "passive_address": "192.0.2.22"}))


async def test_explicit_ha_action_on_unflagged_host(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    await run(nas({}), atype="synology_ha_shutdown")
    assert log[0] == ("cluster", "192.0.2.20")


async def test_single_box_plain_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    out = await run(nas({"mac": "00:11:32:00:00:01"}))
    assert log == [("shutdown", "192.0.2.20")]
    assert "ha" not in out


async def test_dry_run_shows_ha_plan_and_touches_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    out = await run(nas({"ha": True, "passive_address": "192.0.2.22"}), dry_run=True)
    assert log == []
    assert out["dry_run"] is True
    steps = [s["step"] for s in out["plan"]["steps"]]
    assert steps == ["ha_cluster_api", "passive_node_shutdown", "active_shutdown_if_cluster_api_failed"]


async def test_live_actions_off_touches_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    out = await run(nas({"ha": True, "passive_address": "192.0.2.22"}), live=False)
    assert log == []
    assert out["live_disabled"] is True


def test_plan_warns_without_passive_address() -> None:
    plan = synology_shutdown_plan(nas({"ha": True}), None, "synology_shutdown")
    assert plan["ha"] is True
    assert "passive" in plan["warning"]
    only_active = synology_shutdown_plan(nas({"ha": True, "node_a": "192.0.2.21"}), None, "synology_shutdown")
    assert "warning" in only_active
    # As the Inventory form saves it: node_a = active node IP, node_b = passive node IP.
    ui = synology_shutdown_plan(nas({"ha": True, "node_a": "192.0.2.21", "node_b": "192.0.2.22"}), None, "x")
    assert [s["address"] for s in ui["steps"] if s["step"] == "passive_node_shutdown"] == ["192.0.2.22", "192.0.2.21"]
    assert "warning" not in ui


async def test_restore_wakes_both_ha_nodes_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    host = nas({"ha": True, "mac": "00:11:32:00:00:01", "mac_passive": "00:11:32:00:00:02"})
    out = await run(host, atype="wol", dry_run=True)
    assert out["macs"] == ["00:11:32:00:00:01", "00:11:32:00:00:02"]
