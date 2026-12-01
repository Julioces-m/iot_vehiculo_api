import asyncio
import logging
import json

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder

from app.auth.dependencies import get_user_from_access_token
from app.database import DatabaseManager
from app.repositories.sp_repository import StoredProcedureRepository
from app.services.authorization_service import AuthorizationService
from app.services.device_auth_service import DeviceAuthService
from app.websocket.ws_manager import ws_manager
from app.websocket.ack_manager import ack_manager


logger = logging.getLogger(__name__)

router = APIRouter(tags=["WebSocket"])

AUTH_TIMEOUT_SECONDS = 10

TIPO_AUTH_PANEL = "autenticacion_panel"
TIPO_AUTH_DISPOSITIVO = "autenticacion_dispositivo"


def _actualizar_estado_conexion(vehiculo_id: int, conectado: bool):
    """
    Actualiza exclusivamente el indicador de conexion.
    No modifica el ultimo comando registrado.
    """
    with DatabaseManager.get_connection() as conn:
        repo = StoredProcedureRepository(conn)

        repo.sp_actualizar_conexion(
            id_vehiculo=vehiculo_id,
            conectado=conectado,
        )

        conn.commit()


def _obtener_estado(vehiculo_id: int):
    with DatabaseManager.get_connection() as conn:
        repo = StoredProcedureRepository(conn)
        return repo.sp_obtener_estado(vehiculo_id)


async def _rechazar(websocket: WebSocket, motivo: str = "Autenticacion rechazada"):
    try:
        await websocket.close(code=1008, reason=motivo)
    except Exception:
        pass


async def _autenticar_panel(
    websocket: WebSocket,
    vehiculo_id: int,
    token: str,
) -> bool:
    try:
        usuario = get_user_from_access_token(token)

    except HTTPException:
        logger.warning("JWT rechazado. Vehiculo=%s", vehiculo_id)
        await _rechazar(websocket)
        return False

    except Exception:
        logger.exception("Error interno validando JWT. Vehiculo=%s", vehiculo_id)
        await websocket.close(code=1011, reason="Error interno de autenticacion")
        return False

    try:
        AuthorizationService.autorizar_vehiculo(
            usuario=usuario,
            vehiculo_id=vehiculo_id,
            codigo_permiso="vehiculos.monitorear",
            permiso_vehiculo="monitoreo",
        )

    except HTTPException as exc:
        logger.warning(
            "Panel sin autorizacion. Vehiculo=%s Estado=%s",
            vehiculo_id,
            exc.status_code,
        )
        await _rechazar(websocket, "Sin permisos para este vehiculo")
        return False

    except Exception:
        logger.exception("Error interno autorizando panel. Vehiculo=%s", vehiculo_id)
        await websocket.close(code=1011, reason="Error interno de autorizacion")
        return False

    await ws_manager.connect_panel(websocket, vehiculo_id)

    try:
        estado = _obtener_estado(vehiculo_id)

        await websocket.send_json({
            "tipo_evento": "autenticacion_exitosa",
            "rol_conexion": "panel",
            "vehiculo_id": vehiculo_id,
        })

        await websocket.send_json({
            "tipo_evento": "conexion_inicial",
            "vehiculo_id": vehiculo_id,
            "estado": jsonable_encoder(estado),
        })

    except Exception:
        ws_manager.disconnect_panel(websocket, vehiculo_id)
        raise

    logger.info(
        "Panel autenticado y autorizado. Vehiculo=%s Usuario=%s",
        vehiculo_id,
        usuario.get("id_usuario"),
    )

    return True


async def _autenticar_dispositivo(
    websocket: WebSocket,
    vehiculo_id: int,
    token: str,
) -> bool:
    try:
        with DatabaseManager.get_connection() as conn:
            dispositivo = DeviceAuthService.autenticar_dispositivo(
                conn=conn,
                vehiculo_id=vehiculo_id,
                token=token,
            )

            if dispositivo is None:
                await _rechazar(websocket)
                return False

            conn.commit()

    except Exception:
        logger.exception(
            "Error consultando autenticacion del dispositivo. Vehiculo=%s",
            vehiculo_id,
        )
        await websocket.close(code=1011, reason="Error interno de autenticacion")
        return False

    registrada = await ws_manager.connect_device(websocket, vehiculo_id)

    if not registrada:
        await _rechazar(websocket, "Ya existe un dispositivo conectado")
        return False

    estado_actualizado = False

    try:
        _actualizar_estado_conexion(vehiculo_id, True)
        estado_actualizado = True

        await websocket.send_json({
            "tipo_evento": "autenticacion_exitosa",
            "rol_conexion": "dispositivo",
            "vehiculo_id": vehiculo_id,
        })

        await ws_manager.broadcast_to_panels(
            vehiculo_id,
            {
                "tipo_evento": "dispositivo_conectado",
                "vehiculo_id": vehiculo_id,
                "conectado": True,
            },
        )

    except Exception:
        logger.exception(
            "Error finalizando registro del dispositivo. Vehiculo=%s",
            vehiculo_id,
        )

        ws_manager.disconnect_device(websocket, vehiculo_id)

        if estado_actualizado:
            try:
                if not ws_manager.has_authenticated_device(vehiculo_id):
                    _actualizar_estado_conexion(vehiculo_id, False)
            except Exception:
                logger.exception(
                    "No se pudo revertir el estado de conexion. Vehiculo=%s",
                    vehiculo_id,
                )

        raise

    logger.info(
        "Dispositivo autenticado. Vehiculo=%s Dispositivo=%s",
        vehiculo_id,
        dispositivo.get("id_dispositivo"),
    )

    return True


@router.websocket("/ws/vehiculos/{vehiculo_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    vehiculo_id: int,
):
    await websocket.accept()

    rol_conexion = None
    registrado = False

    try:
        if vehiculo_id <= 0:
            await _rechazar(websocket, "Identificador de vehiculo invalido")
            return

        # El primer mensaje debe autenticar la conexion.
        try:
            mensaje = await asyncio.wait_for(
                websocket.receive_json(),
                timeout=AUTH_TIMEOUT_SECONDS,
            )

        except asyncio.TimeoutError:
            await _rechazar(websocket, "Tiempo de autenticacion agotado")
            return

        except (ValueError, TypeError):
            await _rechazar(websocket, "Mensaje de autenticacion invalido")
            return

        if not isinstance(mensaje, dict):
            await _rechazar(websocket, "Formato de autenticacion invalido")
            return

        tipo = mensaje.get("tipo_evento")
        token = mensaje.get("token")

        if (
            not isinstance(token, str)
            or not token
            or len(token) > 4096
        ):
            await _rechazar(websocket, "Credencial invalida")
            return

        if tipo == TIPO_AUTH_PANEL:
            autenticado = await _autenticar_panel(
                websocket,
                vehiculo_id,
                token,
            )

            if not autenticado:
                return

            rol_conexion = "panel"
            registrado = True

        elif tipo == TIPO_AUTH_DISPOSITIVO:
            autenticado = await _autenticar_dispositivo(
                websocket,
                vehiculo_id,
                token,
            )

            if not autenticado:
                return

            rol_conexion = "dispositivo"
            registrado = True

        else:
            await _rechazar(websocket, "Tipo de autenticacion no permitido")
            return

        # El dispositivo autenticado puede confirmar ordenes.
        # Los paneles permanecen exclusivamente como receptores.
        while True:
            mensaje = await websocket.receive()

            if mensaje.get("type") == "websocket.disconnect":
                break

            texto = mensaje.get("text")
            datos_bytes = mensaje.get("bytes")

            if rol_conexion == "panel":
                if texto is not None or datos_bytes is not None:
                    logger.warning(
                        "Mensaje entrante rechazado desde panel. "
                        "Vehiculo=%s",
                        vehiculo_id,
                    )
                    await _rechazar(
                        websocket,
                        "Los paneles no pueden enviar mensajes",
                    )
                    break
                continue

            if rol_conexion != "dispositivo":
                await _rechazar(websocket, "Rol no permitido")
                break

            if datos_bytes is not None or texto is None:
                await _rechazar(
                    websocket,
                    "Formato de confirmacion no permitido",
                )
                break

            try:
                confirmacion = json.loads(texto)
            except (json.JSONDecodeError, TypeError):
                await _rechazar(
                    websocket,
                    "JSON de confirmacion invalido",
                )
                break

            if not isinstance(confirmacion, dict):
                await _rechazar(
                    websocket,
                    "La confirmacion debe ser un objeto JSON",
                )
                break

            tipo_evento = confirmacion.get("tipo_evento")
            id_orden = confirmacion.get("id_orden")
            codigo = confirmacion.get("codigo")
            estado = confirmacion.get("estado")

            if (
                tipo_evento != "ack"
                or not isinstance(id_orden, str)
                or not id_orden.strip()
                or len(id_orden) > 128
                or type(codigo) is not int
                or estado != "ejecutado"
            ):
                await _rechazar(
                    websocket,
                    "Estructura de ACK invalida",
                )
                break

            aceptado = ack_manager.resolve(
                vehiculo_id=vehiculo_id,
                id_orden=id_orden,
                codigo=codigo,
                estado=estado,
            )

            if aceptado:
                logger.info(
                    "ACK de ejecucion aceptado. Vehiculo=%s "
                    "Orden=%s Codigo=%s",
                    vehiculo_id,
                    id_orden,
                    codigo,
                )
            else:
                logger.warning(
                    "ACK sin orden pendiente o con datos "
                    "no coincidentes. Vehiculo=%s Orden=%s Codigo=%s",
                    vehiculo_id,
                    id_orden,
                    codigo,
                )

    except WebSocketDisconnect:
        logger.info(
            "WebSocket desconectado. Vehiculo=%s Rol=%s",
            vehiculo_id,
            rol_conexion,
        )

    except Exception:
        logger.exception(
            "Error en WebSocket. Vehiculo=%s Rol=%s",
            vehiculo_id,
            rol_conexion,
        )

        try:
            await websocket.close(
                code=1011,
                reason="Error interno del servidor",
            )
        except Exception:
            pass

    finally:
        if registrado and rol_conexion == "panel":
            ws_manager.disconnect_panel(
                websocket,
                vehiculo_id,
            )

        elif registrado and rol_conexion == "dispositivo":
            era_dispositivo_actual = ws_manager.disconnect_device(
                websocket,
                vehiculo_id,
            )

            if era_dispositivo_actual:
                ack_manager.cancel_vehicle(vehiculo_id)

                try:
                    if not ws_manager.has_authenticated_device(vehiculo_id):
                        _actualizar_estado_conexion(
                            vehiculo_id=vehiculo_id,
                            conectado=False,
                        )

                        await ws_manager.broadcast_to_panels(
                            vehiculo_id,
                            {
                                "tipo_evento": "dispositivo_desconectado",
                                "vehiculo_id": vehiculo_id,
                                "conectado": False,
                            },
                        )

                except Exception:
                    logger.exception(
                        "Error actualizando desconexion del dispositivo. "
                        "Vehiculo=%s",
                        vehiculo_id,
                    )
