import logging
from typing import Dict, List, Optional

from fastapi import WebSocket


logger = logging.getLogger(__name__)


class ConnectionManager:

    def __init__(self):
        # Conexiones de monitoreo: varios paneles por vehículo.
        self.panel_connections: Dict[int, List[WebSocket]] = {}

        # Conexión física: un dispositivo autenticado por vehículo.
        self.device_connections: Dict[int, WebSocket] = {}

    # ==========================================================
    # PANELES
    # ==========================================================

    async def connect_panel(self, websocket: WebSocket, vehiculo_id: int):
        self.panel_connections.setdefault(vehiculo_id, [])

        if websocket not in self.panel_connections[vehiculo_id]:
            self.panel_connections[vehiculo_id].append(websocket)

        logger.info(
            "Panel autenticado. Vehiculo=%s Paneles=%s",
            vehiculo_id,
            len(self.panel_connections[vehiculo_id])
        )

    def disconnect_panel(self, websocket: WebSocket, vehiculo_id: int):
        conexiones = self.panel_connections.get(vehiculo_id, [])

        if websocket in conexiones:
            conexiones.remove(websocket)

        if not conexiones:
            self.panel_connections.pop(vehiculo_id, None)

        logger.info("Panel desconectado. Vehiculo=%s", vehiculo_id)

    async def broadcast_to_panels(self, vehiculo_id: int, message: dict):
        conexiones = list(self.panel_connections.get(vehiculo_id, []))

        for websocket in conexiones:
            try:
                await websocket.send_json(message)
            except Exception:
                logger.warning(
                    "No se pudo notificar a un panel. Vehiculo=%s",
                    vehiculo_id
                )
                self.disconnect_panel(websocket, vehiculo_id)

    # ==========================================================
    # DISPOSITIVO FISICO
    # ==========================================================

    async def connect_device(
        self,
        websocket: WebSocket,
        vehiculo_id: int
    ) -> bool:
        actual = self.device_connections.get(vehiculo_id)

        if actual is not None and actual is not websocket:
            logger.warning(
                "Dispositivo duplicado rechazado. Vehiculo=%s",
                vehiculo_id
            )
            return False

        self.device_connections[vehiculo_id] = websocket

        logger.info(
            "Dispositivo autenticado y registrado. Vehiculo=%s",
            vehiculo_id
        )

        return True

    def disconnect_device(
        self,
        websocket: WebSocket,
        vehiculo_id: int
    ) -> bool:
        actual = self.device_connections.get(vehiculo_id)

        # Evita que una conexión antigua elimine una conexión nueva.
        if actual is websocket:
            self.device_connections.pop(vehiculo_id, None)

            logger.info(
                "Dispositivo desconectado. Vehiculo=%s",
                vehiculo_id
            )
            return True

        return False

    def has_authenticated_device(self, vehiculo_id: int) -> bool:
        return vehiculo_id in self.device_connections

    async def send_order_to_device(
        self,
        vehiculo_id: int,
        order: dict
    ) -> bool:
        websocket: Optional[WebSocket] = self.device_connections.get(
            vehiculo_id
        )

        if websocket is None:
            logger.warning(
                "Orden no enviada: no existe dispositivo autenticado. "
                "Vehiculo=%s",
                vehiculo_id
            )
            return False

        try:
            await websocket.send_json(order)

            logger.info(
                "Orden transmitida al dispositivo. Vehiculo=%s",
                vehiculo_id
            )
            return True

        except Exception:
            logger.exception(
                "Error transmitiendo orden al dispositivo. Vehiculo=%s",
                vehiculo_id
            )

            self.disconnect_device(websocket, vehiculo_id)
            return False

    # ==========================================================
    # COMPATIBILIDAD CON EL CODIGO EXISTENTE
    # ==========================================================

    async def broadcast_to_vehicle(self, vehiculo_id: int, message: dict):
        """
        Las notificaciones existentes se envían exclusivamente
        a los paneles. Nunca se transmiten como órdenes físicas.
        """
        await self.broadcast_to_panels(vehiculo_id, message)

    async def connect(self, websocket: WebSocket, vehiculo_id: int):
        """
        Compatibilidad temporal con el router WebSocket anterior.
        El router nuevo deberá autenticar antes de registrar.
        """
        await websocket.accept()
        await self.connect_panel(websocket, vehiculo_id)

    def disconnect(self, websocket: WebSocket, vehiculo_id: int):
        self.disconnect_panel(websocket, vehiculo_id)
        self.disconnect_device(websocket, vehiculo_id)


ws_manager = ConnectionManager()
