import asyncio
from typing import Any, Dict, Optional, Tuple


class OrderAckManager:
    def __init__(self) -> None:
        self._pending: Dict[
            Tuple[int, str],
            Tuple[asyncio.Future, int]
        ] = {}
        self._vehicle_locks: Dict[int, asyncio.Lock] = {}

    def vehicle_lock(self, vehiculo_id: int) -> asyncio.Lock:
        if vehiculo_id not in self._vehicle_locks:
            self._vehicle_locks[vehiculo_id] = asyncio.Lock()
        return self._vehicle_locks[vehiculo_id]

    def register(self, vehiculo_id: int, id_orden: str, codigo: int) -> asyncio.Future:
        key = (vehiculo_id, id_orden)
        if key in self._pending:
            raise ValueError("La orden ya est? registrada.")
        future = asyncio.get_running_loop().create_future()
        self._pending[key] = (future, codigo)
        return future

    def resolve(self, vehiculo_id: int, id_orden: str, codigo: int, estado: str) -> bool:
        entry = self._pending.get((vehiculo_id, id_orden))
        if entry is None:
            return False
        future, expected_codigo = entry
        if future.done() or codigo != expected_codigo or estado != "ejecutado":
            return False
        future.set_result({
            "vehiculo_id": vehiculo_id,
            "id_orden": id_orden,
            "codigo": codigo,
            "estado": "ejecutado"
        })
        return True

    async def wait(self, vehiculo_id: int, id_orden: str, future: asyncio.Future, timeout: float = 8.0) -> Dict[str, Any]:
        key = (vehiculo_id, id_orden)
        try:
            return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
        finally:
            current = self._pending.get(key)
            if current is not None and current[0] is future:
                self._pending.pop(key, None)
            if not future.done():
                future.cancel()

    def cancel_order(self, vehiculo_id: int, id_orden: str) -> bool:
        entry = self._pending.pop((vehiculo_id, id_orden), None)
        if entry is None:
            return False
        future, _ = entry
        if not future.done():
            future.cancel()
        return True

    def cancel_vehicle(self, vehiculo_id: int) -> None:
        keys = [key for key in self._pending if key[0] == vehiculo_id]
        for key in keys:
            future, _ = self._pending.pop(key)
            if not future.done():
                future.set_result({
                    "vehiculo_id": vehiculo_id,
                    "id_orden": key[1],
                    "estado": "desconectado"
                })

    def pending_count(self, vehiculo_id: Optional[int] = None) -> int:
        if vehiculo_id is None:
            return len(self._pending)
        return sum(1 for key in self._pending if key[0] == vehiculo_id)


ack_manager = OrderAckManager()
