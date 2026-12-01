
from fastapi import APIRouter, Depends, HTTPException, status

from app.database import DatabaseManager
from app.auth.dependencies import get_current_user
from app.schemas.schemas import DispositivoCreate
from app.services.authorization_service import AuthorizationService
from app.services.device_auth_service import DeviceAuthService


router = APIRouter(
    prefix="/api/v1/dispositivos",
    tags=["Dispositivos"]
)


@router.post("", status_code=status.HTTP_201_CREATED)
def registrar_dispositivo(
    data: DispositivoCreate,
    usuario=Depends(get_current_user)
):
    # 1. Autorizar al usuario sobre el vehículo.
    AuthorizationService.autorizar_vehiculo(
        usuario=usuario,
        vehiculo_id=data.id_vehiculo,
        codigo_permiso="vehiculos.editar"
    )

    # 2. Generar la credencial del dispositivo.
    token = DeviceAuthService.generar_token()
    token_hash = DeviceAuthService.calcular_hash(token)

    # 3. Registrar el dispositivo.
    with DatabaseManager.get_connection() as conn:
        try:
            with conn.cursor() as cursor:

                # Comprobar nuevamente que el vehículo siga activo.
                cursor.execute(
                    """
                    SELECT id_vehiculo, activo
                    FROM vehiculos
                    WHERE id_vehiculo = %s
                    FOR UPDATE
                    """,
                    (data.id_vehiculo,)
                )

                vehiculo = cursor.fetchone()

                if not vehiculo:
                    raise HTTPException(
                        status_code=404,
                        detail="Vehículo no encontrado"
                    )

                if not vehiculo["activo"]:
                    raise HTTPException(
                        status_code=409,
                        detail="No se pueden registrar dispositivos en un vehículo inactivo"
                    )

                cursor.execute(
                    """
                    INSERT INTO dispositivos (
                        id_vehiculo,
                        nombre,
                        token_hash,
                        activo
                    )
                    VALUES (%s, %s, %s, 1)
                    """,
                    (
                        data.id_vehiculo,
                        data.nombre.strip(),
                        token_hash
                    )
                )

                id_dispositivo = cursor.lastrowid

            conn.commit()

            # El token original solo se entrega en esta respuesta.
            return {
                "mensaje": "Dispositivo registrado correctamente",
                "id_dispositivo": id_dispositivo,
                "id_vehiculo": data.id_vehiculo,
                "nombre": data.nombre.strip(),
                "token": token,
                "advertencia": (
                    "Guarda este token. No volverá a mostrarse "
                    "en consultas posteriores."
                )
            }

        except HTTPException:
            conn.rollback()
            raise

        except Exception:
            conn.rollback()
            raise
