from fastapi import HTTPException, status
from datetime import datetime
import asyncio
import uuid
from app.database import DatabaseManager
from app.repositories.sp_repository import StoredProcedureRepository
from app.websocket.ws_manager import ws_manager
from app.websocket.ack_manager import ack_manager

class VehicleService:
    @staticmethod
    async def ejecutar_movimiento_individual(
        vehiculo_id: int,
        comando_input: str,
        origen: str = "API"
    ):
        # 1. Validar veh?culo y comando. No mantener abierta
        #    la conexi?n SQL durante la espera del dispositivo.
        with DatabaseManager.get_connection() as conn:
            repo = StoredProcedureRepository(conn)

            vehiculo = repo.sp_obtener_vehiculo(vehiculo_id)

            if not vehiculo or not vehiculo.get("activo"):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Vehiculo no encontrado o inactivo"
                )

            comandos = repo.sp_obtener_comandos_vehiculo(vehiculo_id)
            cmd_valido = None

            for comando in comandos:
                if not comando.get("activo", 1):
                    continue

                if (
                    str(comando["nombre"]).upper()
                    == str(comando_input).upper()
                    or str(comando["codigo"]) == str(comando_input)
                    or str(comando["id_comando"]) == str(comando_input)
                ):
                    cmd_valido = comando
                    break

            if not cmd_valido:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Comando no valido para este vehiculo"
                )

        # 2. El firmware actual solo admite c?digos f?sicos 1-11.
        try:
            codigo = int(cmd_valido["codigo"])
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="El codigo del comando no es numerico"
            )

        if not 1 <= codigo <= 11:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Codigo fuera del rango admitido por el dispositivo"
            )

        # Una sola orden activa por veh?culo.
        async with ack_manager.vehicle_lock(vehiculo_id):
            # 3. Registrar el ACK antes de transmitir para evitar
            #    perder respuestas que lleguen inmediatamente.
            id_orden = str(uuid.uuid4())

            try:
                future = ack_manager.register(
                    vehiculo_id=vehiculo_id,
                    id_orden=id_orden,
                    codigo=codigo,
                )
            except ValueError:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="No se pudo registrar la orden pendiente"
                )

            order_payload = {
                "tipo_evento": "orden",
                "id_orden": id_orden,
                "codigo": codigo,
            }

            # 4. Enviar la orden al dispositivo autenticado.
            try:
                enviado = await ws_manager.send_order_to_device(
                    vehiculo_id,
                    order_payload,
                )
            except asyncio.CancelledError:
                ack_manager.cancel_order(vehiculo_id, id_orden)
                raise

            if not enviado:
                ack_manager.cancel_order(vehiculo_id, id_orden)

                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="No se pudo enviar la orden al dispositivo"
                )

            # 5. Esperar confirmaci?n real de ejecuci?n.
            try:
                confirmacion = await ack_manager.wait(
                    vehiculo_id=vehiculo_id,
                    id_orden=id_orden,
                    future=future,
                    timeout=8.0,
                )

            except asyncio.TimeoutError:
                raise HTTPException(
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    detail="El dispositivo no confirmo la ejecucion a tiempo"
                )

            if confirmacion.get("estado") != "ejecutado":
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="El dispositivo se desconecto antes de confirmar"
                )

            # 6. Solo despu?s del ACK v?lido registrar estado e historial.
            try:
                with DatabaseManager.get_connection() as conn:
                    repo = StoredProcedureRepository(conn)

                    repo.sp_actualizar_estado(
                        vehiculo_id,
                        cmd_valido["id_comando"],
                        conectado=True,
                    )

                    repo.sp_registrar_historial(
                        vehiculo_id,
                        cmd_valido["id_comando"],
                        origen,
                    )

                    conn.commit()

            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass

                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=(
                        "El dispositivo confirmo la ejecucion, "
                        "pero no se pudo registrar en la base de datos"
                    )
                )

            # 7. Notificar a los paneles despu?s de la confirmaci?n.
            event_payload = {
                "tipo_evento": "movimiento_individual",
                "vehiculo_id": vehiculo_id,
                "id_orden": id_orden,
                "comando": cmd_valido["nombre"],
                "codigo": codigo,
                "estado": confirmacion["estado"],
                "origen": origen,
                "timestamp": datetime.utcnow().isoformat(),
            }

            await ws_manager.broadcast_to_vehicle(
                vehiculo_id,
                event_payload,
            )

            return {
                "status": "ok",
                "mensaje": "Movimiento confirmado por el dispositivo",
                "data": event_payload,
            }

    @staticmethod
    def obtener_historial_reciente(vehiculo_id: int) -> list:
        with DatabaseManager.get_connection() as conn:
            repo = StoredProcedureRepository(conn)
            vehiculo = repo.sp_obtener_vehiculo(vehiculo_id)
            if not vehiculo:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vehículo no encontrado")
            
            # Devuelve como MÁXIMO los 10 movimientos más recientes
            historial = repo.sp_obtener_historial(vehiculo_id)
            return historial[:10]