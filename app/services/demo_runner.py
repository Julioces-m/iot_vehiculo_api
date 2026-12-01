import asyncio
import logging
import uuid
from datetime import datetime

from app.database import DatabaseManager
from app.repositories.sp_repository import StoredProcedureRepository
from app.websocket.ws_manager import ws_manager
from app.websocket.ack_manager import ack_manager


logger = logging.getLogger(__name__)

ACK_TIMEOUT = 8.0


class DemoCancelled(Exception):
    """La demostraci?n recibi? una solicitud de cancelaci?n."""


class DemoExecutionError(Exception):
    """Error durante la ejecuci?n f?sica de una demostraci?n."""


class DemoExecutionManager:

    def __init__(self):
        self._running_demos: dict[int, asyncio.Task] = {}
        self._cancel_events: dict[int, asyncio.Event] = {}

    def is_running(self, vehiculo_id: int) -> bool:
        task = self._running_demos.get(vehiculo_id)
        return task is not None and not task.done()

    def cancel_demo(self, vehiculo_id: int) -> bool:
        if not self.is_running(vehiculo_id):
            return False

        event = self._cancel_events.get(vehiculo_id)
        if event is None:
            return False

        event.set()
        return True

    async def _send_and_confirm(
        self,
        vehiculo_id: int,
        codigo: int,
        cancel_event: asyncio.Event | None = None,
    ) -> dict:
        """
        Env?a una orden f?sica y espera su ACK.
        Este m?todo NO adquiere vehicle_lock: el llamador
        debe mantener el bloqueo durante toda la demostraci?n.
        """
        id_orden = str(uuid.uuid4())

        try:
            future = ack_manager.register(
                vehiculo_id=vehiculo_id,
                id_orden=id_orden,
                codigo=codigo,
            )
        except ValueError as exc:
            raise DemoExecutionError(
                "No se pudo registrar el ACK de la orden"
            ) from exc

        payload = {
            "tipo_evento": "orden",
            "id_orden": id_orden,
            "codigo": codigo,
        }

        try:
            enviado = await ws_manager.send_order_to_device(
                vehiculo_id,
                payload,
            )
        except asyncio.CancelledError:
            ack_manager.cancel_order(vehiculo_id, id_orden)
            raise

        if not enviado:
            ack_manager.cancel_order(vehiculo_id, id_orden)
            raise DemoExecutionError(
                f"No se pudo enviar el comando f?sico {codigo}"
            )

        ack_task = asyncio.create_task(
            ack_manager.wait(
                vehiculo_id=vehiculo_id,
                id_orden=id_orden,
                future=future,
                timeout=ACK_TIMEOUT,
            )
        )

        cancel_task = None

        if cancel_event is not None:
            cancel_task = asyncio.create_task(cancel_event.wait())

        try:
            if cancel_task is None:
                confirmation = await ack_task
            else:
                done, _ = await asyncio.wait(
                    {ack_task, cancel_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )

                # La cancelaci?n tiene prioridad para evitar
                # iniciar el siguiente paso de la secuencia.
                if cancel_task in done and cancel_event.is_set():
                    ack_task.cancel()
                    await asyncio.gather(
                        ack_task,
                        return_exceptions=True,
                    )
                    raise DemoCancelled()

                confirmation = await ack_task

            if confirmation.get("estado") != "ejecutado":
                raise DemoExecutionError(
                    f"El dispositivo no confirm? el comando {codigo}: "
                    f"{confirmation.get('estado')}"
                )

            return confirmation

        except asyncio.TimeoutError as exc:
            raise DemoExecutionError(
                f"Timeout esperando ACK del comando {codigo}"
            ) from exc

        except asyncio.CancelledError:
            ack_task.cancel()
            await asyncio.gather(
                ack_task,
                return_exceptions=True,
            )
            ack_manager.cancel_order(vehiculo_id, id_orden)
            raise

        finally:
            if cancel_task is not None:
                cancel_task.cancel()
                await asyncio.gather(
                    cancel_task,
                    return_exceptions=True,
                )

    @staticmethod
    def _obtener_comandos_activos(vehiculo_id: int) -> tuple[dict, dict]:
        with DatabaseManager.get_connection() as conn:
            repo = StoredProcedureRepository(conn)
            comandos = repo.sp_obtener_comandos_vehiculo(vehiculo_id)

        comandos_por_id = {}

        for comando in comandos:
            if not comando.get("activo"):
                continue

            id_comando = int(comando["id_comando"])
            codigo = int(comando["codigo"])

            comandos_por_id[id_comando] = {
                **comando,
                "id_comando": id_comando,
                "codigo": codigo,
            }

        comando_detener = next(
            (
                comando
                for comando in comandos_por_id.values()
                if comando["codigo"] == 11
            ),
            None,
        )

        if comando_detener is None:
            raise DemoExecutionError(
                "El veh?culo no tiene activo el comando DETENER (11)"
            )

        return comando_detener, comandos_por_id

    @staticmethod
    def _validar_movimientos(movimientos: list, comandos_por_id: dict):
        for indice, movimiento in enumerate(movimientos, start=1):
            try:
                id_comando = int(movimiento["id_comando"])
                codigo_recibido = int(movimiento["codigo"])
            except (KeyError, TypeError, ValueError) as exc:
                raise DemoExecutionError(
                    f"Movimiento {indice}: faltan datos de comando v?lidos"
                ) from exc

            comando_db = comandos_por_id.get(id_comando)

            if comando_db is None:
                raise DemoExecutionError(
                    f"Movimiento {indice}: comando {id_comando} "
                    "inexistente o inactivo para este veh?culo"
                )

            if comando_db["codigo"] != codigo_recibido:
                raise DemoExecutionError(
                    f"Movimiento {indice}: el c?digo recibido "
                    f"({codigo_recibido}) no coincide con el c?digo "
                    f"activo en BD ({comando_db['codigo']})"
                )

            try:
                duracion = int(movimiento["duracion_ms"])
                pausa = int(movimiento["pausa_ms"])
                int(movimiento["orden"])
            except (KeyError, TypeError, ValueError) as exc:
                raise DemoExecutionError(
                    f"Movimiento {indice}: duraci?n, pausa u orden inv?lidos"
                ) from exc

            if duracion < 0 or pausa < 0:
                raise DemoExecutionError(
                    f"Movimiento {indice}: duraci?n y pausa deben ser "
                    "mayores o iguales a cero"
                )

    @staticmethod
    def _registrar_confirmacion(
        vehiculo_id: int,
        id_comando: int,
        origen: str,
    ):
        """
        Registra exclusivamente ?rdenes que ya recibieron ACK.
        La conexi?n SQL se cierra antes de notificar al panel.
        """
        with DatabaseManager.get_connection() as conn:
            repo = StoredProcedureRepository(conn)

            repo.sp_actualizar_estado(
                id_vehiculo=vehiculo_id,
                id_comando=id_comando,
                conectado=True,
            )

            repo.sp_registrar_historial(
                id_vehiculo=vehiculo_id,
                id_comando=id_comando,
                origen=origen,
            )

            conn.commit()

    async def _notificar(
        self,
        vehiculo_id: int,
        evento: dict,
    ):
        await ws_manager.broadcast_to_panels(
            vehiculo_id,
            evento,
        )

    async def _intentar_detener(
        self,
        vehiculo_id: int,
        demo_id: int,
        comando_detener: dict,
    ) -> bool:
        """
        Intenta detener f?sicamente el veh?culo.
        No afirma que se detuvo si no recibe ACK.
        """
        if not ws_manager.has_authenticated_device(vehiculo_id):
            logger.error(
                "No se puede enviar DETENER: dispositivo desconectado. "
                "Vehiculo=%s Demo=%s",
                vehiculo_id,
                demo_id,
            )
            return False

        try:
            confirmacion = await self._send_and_confirm(
                vehiculo_id=vehiculo_id,
                codigo=11,
                cancel_event=None,
            )

            try:
                self._registrar_confirmacion(
                    vehiculo_id,
                    comando_detener["id_comando"],
                    f"DEMO {demo_id} - PARADA",
                )
            except Exception:
                logger.exception(
                    "DETENER confirmado f?sicamente, pero fall? "
                    "el registro en BD. Vehiculo=%s Demo=%s",
                    vehiculo_id,
                    demo_id,
                )

            await self._notificar(
                vehiculo_id,
                {
                    "tipo_evento": "demo_detener",
                    "vehiculo_id": vehiculo_id,
                    "demo_id": demo_id,
                    "codigo": 11,
                    "estado": confirmacion["estado"],
                    "timestamp": datetime.utcnow().isoformat(),
                },
            )

            return True

        except Exception:
            logger.exception(
                "No se pudo confirmar DETENER. Vehiculo=%s Demo=%s",
                vehiculo_id,
                demo_id,
            )
            return False

    async def _esperar_duracion(
        self,
        cancel_event: asyncio.Event,
        duracion_ms: int,
    ) -> bool:
        """
        Retorna True si se solicit? cancelaci?n.
        Retorna False cuando termin? la duraci?n.
        """
        duracion_sec = max(0, duracion_ms) / 1000.0

        try:
            await asyncio.wait_for(
                cancel_event.wait(),
                timeout=duracion_sec,
            )
            return True
        except asyncio.TimeoutError:
            return cancel_event.is_set()

    async def _esperar_pausa(
        self,
        cancel_event: asyncio.Event,
        pausa_ms: int,
    ) -> bool:
        pausa_sec = max(0, pausa_ms) / 1000.0

        if pausa_sec <= 0:
            return cancel_event.is_set()

        try:
            await asyncio.wait_for(
                cancel_event.wait(),
                timeout=pausa_sec,
            )
            return True
        except asyncio.TimeoutError:
            return cancel_event.is_set()

    async def run_demo_task(
        self,
        vehiculo_id: int,
        demo_id: int,
        movimientos: list,
        cancel_event: asyncio.Event | None = None,
    ):
        if cancel_event is None:
            cancel_event = asyncio.Event()

        self._cancel_events[vehiculo_id] = cancel_event

        comando_detener = None
        parada_confirmada = False
        motivo_cancelacion = False

        try:
            # Resolver DETENER antes de enviar cualquier movimiento.
            comando_detener, comandos_por_id = (
                self._obtener_comandos_activos(vehiculo_id)
            )

            # Validar toda la secuencia antes de enviar la primera orden.
            self._validar_movimientos(
                movimientos,
                comandos_por_id,
            )

            await self._notificar(
                vehiculo_id,
                {
                    "tipo_evento": "demo_inicio",
                    "vehiculo_id": vehiculo_id,
                    "demo_id": demo_id,
                    "timestamp": datetime.utcnow().isoformat(),
                },
            )

            # Un solo bloqueo para toda la secuencia.
            async with ack_manager.vehicle_lock(vehiculo_id):

                for mov in movimientos:
                    if cancel_event.is_set():
                        motivo_cancelacion = True
                        break

                    try:
                        codigo = int(mov["codigo"])
                        id_comando = int(mov["id_comando"])
                        orden = int(mov["orden"])
                        duracion_ms = int(mov["duracion_ms"])
                        pausa_ms = int(mov["pausa_ms"])
                    except (KeyError, TypeError, ValueError) as exc:
                        raise DemoExecutionError(
                            "Movimiento de DEMO con datos incompletos "
                            "o inv?lidos"
                        ) from exc

                    if not 1 <= codigo <= 11:
                        raise DemoExecutionError(
                            f"C?digo f?sico fuera de rango: {codigo}"
                        )

                    if duracion_ms < 0 or pausa_ms < 0:
                        raise DemoExecutionError(
                            "La duraci?n y la pausa no pueden ser negativas"
                        )

                    # Enviar el movimiento y esperar ACK.
                    await self._send_and_confirm(
                        vehiculo_id,
                        codigo,
                        cancel_event,
                    )

                    # Si el movimiento ya es DETENER, no duplicarlo.
                    if codigo == 11:
                        parada_confirmada = True
                    else:
                        parada_confirmada = False

                    # Registrar despu?s de la confirmaci?n f?sica.
                    self._registrar_confirmacion(
                        vehiculo_id,
                        id_comando,
                        f"DEMO {demo_id}",
                    )

                    await self._notificar(
                        vehiculo_id,
                        {
                            "tipo_evento": "demo_movimiento",
                            "vehiculo_id": vehiculo_id,
                            "demo_id": demo_id,
                            "id_comando": id_comando,
                            "comando": mov.get("comando"),
                            "codigo": codigo,
                            "orden": orden,
                            "duracion_ms": duracion_ms,
                            "pausa_ms": pausa_ms,
                            "estado": "ejecutado",
                            "origen": f"DEMO {demo_id}",
                            "timestamp": datetime.utcnow().isoformat(),
                        },
                    )

                    # Esperar duraci?n con vigilancia de cancelaci?n.
                    cancelado = await self._esperar_duracion(
                        cancel_event,
                        duracion_ms,
                    )

                    if cancelado:
                        motivo_cancelacion = True

                        if codigo != 11:
                            parada_confirmada = await self._intentar_detener(
                                vehiculo_id,
                                demo_id,
                                comando_detener,
                            )

                        break

                    # Detener antes de iniciar el siguiente movimiento.
                    if codigo != 11:
                        parada_confirmada = await self._intentar_detener(
                            vehiculo_id,
                            demo_id,
                            comando_detener,
                        )

                        if not parada_confirmada:
                            raise DemoExecutionError(
                                "No se confirm? la parada entre movimientos. "
                                "La DEMO fue interrumpida"
                            )

                    # La pausa ocurre despu?s de la parada confirmada.
                    cancelado = await self._esperar_pausa(
                        cancel_event,
                        pausa_ms,
                    )

                    if cancelado:
                        motivo_cancelacion = True
                        break

                if cancel_event.is_set():
                    motivo_cancelacion = True

            # El bloqueo se libera antes de las notificaciones finales.
            if motivo_cancelacion:
                await self._notificar(
                    vehiculo_id,
                    {
                        "tipo_evento": "demo_cancelada",
                        "vehiculo_id": vehiculo_id,
                        "demo_id": demo_id,
                        "parada_confirmada": parada_confirmada,
                        "timestamp": datetime.utcnow().isoformat(),
                    },
                )
            else:
                await self._notificar(
                    vehiculo_id,
                    {
                        "tipo_evento": "demo_fin",
                        "vehiculo_id": vehiculo_id,
                        "demo_id": demo_id,
                        "parada_confirmada": parada_confirmada,
                        "timestamp": datetime.utcnow().isoformat(),
                    },
                )

        except DemoCancelled:
            motivo_cancelacion = True

            if comando_detener is not None:
                try:
                    async with ack_manager.vehicle_lock(vehiculo_id):
                        parada_confirmada = await self._intentar_detener(
                            vehiculo_id,
                            demo_id,
                            comando_detener,
                        )
                except Exception:
                    logger.exception(
                        "Error durante parada por cancelaci?n"
                    )

            await self._notificar(
                vehiculo_id,
                {
                    "tipo_evento": "demo_cancelada",
                    "vehiculo_id": vehiculo_id,
                    "demo_id": demo_id,
                    "parada_confirmada": parada_confirmada,
                    "timestamp": datetime.utcnow().isoformat(),
                },
            )

        except asyncio.CancelledError:
            # Cancelaci?n externa de la tarea: intentar parada protegida.
            if comando_detener is not None:
                try:
                    await asyncio.shield(
                        self._intentar_detener(
                            vehiculo_id,
                            demo_id,
                            comando_detener,
                        )
                    )
                except Exception:
                    logger.exception(
                        "No se pudo completar la parada protegida"
                    )
            raise

        except Exception as exc:
            logger.exception(
                "Error ejecutando DEMO %s del veh?culo %s",
                demo_id,
                vehiculo_id,
            )

            # Ante un fallo, intentar parada si el dispositivo sigue conectado.
            if comando_detener is not None:
                try:
                    async with ack_manager.vehicle_lock(vehiculo_id):
                        parada_confirmada = await self._intentar_detener(
                            vehiculo_id,
                            demo_id,
                            comando_detener,
                        )
                except Exception:
                    logger.exception(
                        "Error intentando parada despu?s del fallo"
                    )

            try:
                await self._notificar(
                    vehiculo_id,
                    {
                        "tipo_evento": "demo_error",
                        "vehiculo_id": vehiculo_id,
                        "demo_id": demo_id,
                        "error": str(exc),
                        "parada_confirmada": parada_confirmada,
                        "timestamp": datetime.utcnow().isoformat(),
                    },
                )
            except Exception:
                logger.exception(
                    "No se pudo notificar el error de la DEMO"
                )

        finally:
            current_task = asyncio.current_task()

            if self._running_demos.get(vehiculo_id) is current_task:
                self._running_demos.pop(vehiculo_id, None)

            if self._cancel_events.get(vehiculo_id) is cancel_event:
                self._cancel_events.pop(vehiculo_id, None)

    def start_demo(
        self,
        vehiculo_id: int,
        demo_id: int,
        movimientos: list,
    ) -> bool:
        if self.is_running(vehiculo_id):
            return False

        cancel_event = asyncio.Event()
        self._cancel_events[vehiculo_id] = cancel_event

        task = asyncio.create_task(
            self.run_demo_task(
                vehiculo_id,
                demo_id,
                movimientos,
                cancel_event,
            )
        )

        self._running_demos[vehiculo_id] = task
        return True


demo_manager = DemoExecutionManager()
