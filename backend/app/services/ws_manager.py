"""Gestionnaire WebSocket isolé par entreprise (tenant_id)."""

from collections import defaultdict
from typing import Any, Dict, Set
from fastapi import WebSocket


class TenantWSManager:
    def __init__(self) -> None:
        self._connections: Dict[str, Set[WebSocket]] = defaultdict(set)

    async def connect(self, tenant_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections[tenant_id].add(websocket)

    def disconnect(self, tenant_id: str, websocket: WebSocket) -> None:
        conns = self._connections.get(tenant_id)
        if conns and websocket in conns:
            conns.discard(websocket)
        if conns is not None and len(conns) == 0:
            self._connections.pop(tenant_id, None)

    async def broadcast_tenant(self, tenant_id: str, event: Dict[str, Any]) -> None:
        dead = []
        for ws in list(self._connections.get(tenant_id, set())):
            try:
                await ws.send_json(event)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(tenant_id, ws)


ws_manager = TenantWSManager()
