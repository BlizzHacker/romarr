"""Proxmox VE Windows Gaming VM controller (connect to existing VM or clone from template)."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import requests

NODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
VM_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$")


class ProxmoxVMController:
    """Control Proxmox VE QEMU VMs for on-demand Windows gaming and ROMarr agent dispatch."""

    def __init__(
        self,
        host: str,
        token_id: str,
        token_secret: str,
        *,
        port: int = 8006,
        verify_ssl: bool = False,
        session: requests.Session | None = None,
    ):
        clean_host = str(host or "").strip().removeprefix("https://").removeprefix("http://").rstrip("/")
        if not clean_host or "/" in clean_host:
            raise ValueError("Invalid Proxmox host")
        if not token_id or not token_secret:
            raise ValueError("Proxmox API token_id and token_secret are required")
        self.base_url = f"https://{clean_host}:{int(port)}/api2/json"
        self.verify_ssl = bool(verify_ssl)
        self.http = session or requests.Session()
        self.headers = {"Authorization": f"PVEAPIToken={token_id}={token_secret}"}

    @staticmethod
    def _validate_node(node: str) -> str:
        clean = str(node or "").strip()
        if not NODE_RE.fullmatch(clean):
            raise ValueError(f"Invalid Proxmox node name: {node!r}")
        return clean

    @staticmethod
    def _validate_vmid(vmid: int) -> int:
        val = int(vmid)
        if not 100 <= val <= 999999999:
            raise ValueError(f"Invalid Proxmox VMID: {vmid}")
        return val

    def _request(self, method: str, path: str, *, data: dict[str, Any] | None = None) -> Any:
        resp = self.http.request(
            method,
            self.base_url + path,
            headers=self.headers,
            data=data,
            verify=self.verify_ssl,
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
        return payload.get("data")

    def list_nodes(self) -> list[dict[str, Any]]:
        rows = self._request("GET", "/nodes") or []
        return [{"node": r.get("node"), "status": r.get("status"), "cpu": r.get("cpu"), "maxmem": r.get("maxmem")} for r in rows]

    def list_vms(self, node: str) -> list[dict[str, Any]]:
        n = self._validate_node(node)
        rows = self._request("GET", f"/nodes/{quote(n, safe='')}/qemu") or []
        return [
            {
                "vmid": int(r["vmid"]),
                "name": str(r.get("name") or f"vm-{r['vmid']}"),
                "status": str(r.get("status") or "unknown"),
                "template": bool(r.get("template")),
                "cpus": r.get("cpus", 0),
                "maxmem": r.get("maxmem", 0),
            }
            for r in sorted(rows, key=lambda item: int(item.get("vmid", 0)))
        ]

    def vm_status(self, node: str, vmid: int) -> dict[str, Any]:
        n = self._validate_node(node)
        vid = self._validate_vmid(vmid)
        data = self._request("GET", f"/nodes/{quote(n, safe='')}/qemu/{vid}/status/current") or {}
        return {
            "node": n,
            "vmid": vid,
            "name": data.get("name", f"vm-{vid}"),
            "status": data.get("status", "unknown"),
            "uptime": data.get("uptime", 0),
            "qmpstatus": data.get("qmpstatus", ""),
        }

    def start_vm(self, node: str, vmid: int) -> dict[str, Any]:
        n = self._validate_node(node)
        vid = self._validate_vmid(vmid)
        upid = self._request("POST", f"/nodes/{quote(n, safe='')}/qemu/{vid}/status/start")
        return {"ok": True, "action": "start", "node": n, "vmid": vid, "upid": upid}

    def stop_vm(self, node: str, vmid: int, *, graceful: bool = True) -> dict[str, Any]:
        n = self._validate_node(node)
        vid = self._validate_vmid(vmid)
        endpoint = "shutdown" if graceful else "stop"
        upid = self._request("POST", f"/nodes/{quote(n, safe='')}/qemu/{vid}/status/{endpoint}")
        return {"ok": True, "action": endpoint, "node": n, "vmid": vid, "upid": upid}

    def clone_gaming_vm(
        self,
        node: str,
        template_vmid: int,
        new_vmid: int,
        name: str,
        *,
        full: bool = False,
    ) -> dict[str, Any]:
        """Clone a Windows Gaming VM template into a new VMID."""
        n = self._validate_node(node)
        src_id = self._validate_vmid(template_vmid)
        dst_id = self._validate_vmid(new_vmid)
        clean_name = str(name or "").strip()
        if not VM_NAME_RE.fullmatch(clean_name):
            raise ValueError(f"Invalid VM name: {name!r}")
        upid = self._request(
            "POST",
            f"/nodes/{quote(n, safe='')}/qemu/{src_id}/clone",
            data={"newid": dst_id, "name": clean_name, "full": 1 if full else 0},
        )
        return {"ok": True, "action": "clone", "node": n, "template_vmid": src_id, "new_vmid": dst_id, "name": clean_name, "upid": upid}

    def dispatch_to_vm_agent(
        self,
        vm_agent_url: str,
        action: str,
        payload: dict[str, Any] | None = None,
        *,
        api_key: str = "",
    ) -> dict[str, Any]:
        """Forward an install/preset/launch command to the ROMarr Local Agent inside the Windows VM."""
        url = str(vm_agent_url or "").strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ValueError("VM agent URL must start with http:// or https://")
        headers = {"X-Api-Key": api_key} if api_key else {}
        resp = self.http.post(
            f"{url}/api/v1/agent/execute",
            json={"action": action, "payload": payload or {}},
            headers=headers,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()
