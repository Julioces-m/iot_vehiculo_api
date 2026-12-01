
from fastapi import APIRouter, Depends, HTTPException, status
from pymysql.err import IntegrityError

from app.database import DatabaseManager
from app.repositories.sp_repository import StoredProcedureRepository
from app.schemas.schemas import ComandoCreate, ComandoUpdate
from app.auth.dependencies import get_current_user
from app.services.authorization_service import AuthorizationService


router = APIRouter(
    prefix="/api/v1/comandos",
    tags=["Comandos"]
)


# ---------------------------------------------------------
# CREAR COMANDO
# ---------------------------------------------------------

@router.post("", status_code=status.HTTP_201_CREATED)
def crear_comando(
    data: ComandoCreate,
    usuario: dict = Depends(get_current_user)
):
    # Autorizar al usuario sobre el vehículo indicado.
    AuthorizationService.autorizar_vehiculo(
        usuario=usuario,
        vehiculo_id=data.id_vehiculo,
        codigo_permiso="vehiculos.editar"
    )

    with DatabaseManager.get_connection() as conn:
        try:
            repo = StoredProcedureRepository(conn)

            cmd_id = repo.sp_crear_comando(
                data.id_vehiculo,
                data.nombre,
                data.codigo,
                data.descripcion
            )

            conn.commit()

            return {
                "id_comando": cmd_id,
                "id_vehiculo": data.id_vehiculo,
                "mensaje": "Comando creado correctamente"
            }

        except IntegrityError:
            conn.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ya existe un comando con ese nombre o código para este vehículo"
            )
        except Exception:
            conn.rollback()
            raise


# ---------------------------------------------------------
# CONSULTAR COMANDOS DE UN VEHÍCULO
# ---------------------------------------------------------

@router.get("/vehiculo/{vehiculo_id}")
def obtener_comandos(
    vehiculo_id: int,
    usuario: dict = Depends(get_current_user)
):
    AuthorizationService.autorizar_vehiculo(
        usuario=usuario,
        vehiculo_id=vehiculo_id,
        codigo_permiso="vehiculos.ver"
    )

    with DatabaseManager.get_connection() as conn:
        repo = StoredProcedureRepository(conn)

        return repo.sp_obtener_comandos_vehiculo(vehiculo_id)


# ---------------------------------------------------------
# ACTUALIZAR COMANDO
# ---------------------------------------------------------

@router.put("/{comando_id}")
def actualizar_comando(
    comando_id: int,
    data: ComandoUpdate,
    usuario: dict = Depends(get_current_user)
):
    with DatabaseManager.get_connection() as conn:

        # Obtener el comando y su vehículo.
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    id_comando,
                    id_vehiculo,
                    nombre,
                    codigo,
                    descripcion,
                    activo
                FROM comandos
                WHERE id_comando = %s
                """,
                (comando_id,)
            )

            existente = cursor.fetchone()

        if not existente:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Comando no encontrado"
            )

        # Autorizar sobre el vehículo al que pertenece el comando.
        AuthorizationService.autorizar_vehiculo(
            usuario=usuario,
            vehiculo_id=existente["id_vehiculo"],
            codigo_permiso="vehiculos.editar"
        )

        campos_enviados = data.model_fields_set

        # Conservar descripción y estado cuando no se envíen.
        descripcion = (
            data.descripcion
            if "descripcion" in campos_enviados
            else existente["descripcion"]
        )

        activo = (
            data.activo
            if "activo" in campos_enviados
            else bool(existente["activo"])
        )

        try:
            repo = StoredProcedureRepository(conn)

            repo.sp_actualizar_comando(
                comando_id,
                data.nombre,
                data.codigo,
                descripcion,
                activo
            )

            conn.commit()

            return {
                "id_comando": comando_id,
                "id_vehiculo": existente["id_vehiculo"],
                "activo": activo,
                "mensaje": "Comando actualizado correctamente"
            }

        except IntegrityError:
            conn.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ya existe otro comando con ese nombre o código para este vehículo"
            )
        except Exception:
            conn.rollback()
            raise


# ---------------------------------------------------------
# DESACTIVAR COMANDO (ELIMINACIÓN LÓGICA)
# ---------------------------------------------------------

@router.delete("/{comando_id}")
def eliminar_comando(
    comando_id: int,
    usuario: dict = Depends(get_current_user)
):
    with DatabaseManager.get_connection() as conn:

        # Verificar existencia y obtener el vehículo propietario.
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT id_comando, id_vehiculo, activo
                FROM comandos
                WHERE id_comando = %s
                """,
                (comando_id,)
            )

            existente = cursor.fetchone()

        if not existente:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Comando no encontrado"
            )

        AuthorizationService.autorizar_vehiculo(
            usuario=usuario,
            vehiculo_id=existente["id_vehiculo"],
            codigo_permiso="vehiculos.editar"
        )

        if not existente["activo"]:
            return {
                "id_comando": comando_id,
                "activo": False,
                "mensaje": "El comando ya estaba desactivado"
            }

        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE comandos
                    SET activo = 0
                    WHERE id_comando = %s
                    """,
                    (comando_id,)
                )

            conn.commit()

            return {
                "id_comando": comando_id,
                "activo": False,
                "mensaje": "Comando desactivado correctamente"
            }

        except Exception:
            conn.rollback()
            raise
