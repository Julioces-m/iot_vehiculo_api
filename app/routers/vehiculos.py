
from fastapi import APIRouter, Depends, HTTPException, status

from app.database import DatabaseManager
from app.repositories.sp_repository import StoredProcedureRepository
from app.schemas.schemas import VehiculoCreate, VehiculoUpdate
from app.auth.dependencies import get_current_user
from app.services.authorization_service import AuthorizationService


router = APIRouter(
    prefix="/api/v1/vehiculos",
    tags=["Vehículos"]
)


# =========================================================
# FUNCIONES AUXILIARES
# =========================================================

def validar_modelo(conn, id_modelo, nombre_modelo):
    """
    Valida que el modelo exista, esté activo
    y coincida con el nombre proporcionado.
    """

    if id_modelo is None:
        return None

    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT id_modelo, nombre, activo
            FROM modelos
            WHERE id_modelo = %s
            """,
            (id_modelo,)
        )

        modelo = cursor.fetchone()

    if not modelo:
        raise HTTPException(
            status_code=404,
            detail="Modelo no encontrado"
        )

    if not modelo["activo"]:
        raise HTTPException(
            status_code=400,
            detail="El modelo seleccionado está inactivo"
        )

    if modelo["nombre"].strip().casefold() != nombre_modelo.strip().casefold():
        raise HTTPException(
            status_code=422,
            detail="El nombre del modelo no coincide con el catálogo"
        )

    return modelo


def validar_empresa_creacion(conn, usuario, id_empresa):
    """
    Valida los permisos para crear un vehículo
    dentro de una empresa.
    """

    permiso_global = AuthorizationService.verificar_permiso(
        usuario,
        "vehiculos.crear"
    )

    if id_empresa is None:

        if permiso_global:
            return None

        raise HTTPException(
            status_code=403,
            detail="Debes especificar una empresa para crear el vehículo"
        )

    empresa = AuthorizationService.verificar_empresa_activa(
        conn,
        id_empresa
    )

    if permiso_global:
        return empresa

    pertenece = AuthorizationService.usuario_pertenece_empresa(
        conn,
        usuario["id_usuario"],
        id_empresa
    )

    if not pertenece:
        raise HTTPException(
            status_code=403,
            detail="No perteneces a la empresa indicada"
        )

    tiene_permiso = AuthorizationService.verificar_permiso(
        usuario,
        "vehiculos.crear",
        id_empresa
    )

    if not tiene_permiso:
        raise HTTPException(
            status_code=403,
            detail="No tienes permiso para crear vehículos"
        )

    return empresa


def tiene_asignacion_activa(conn, id_usuario, vehiculo_id):
    """
    Comprueba si el usuario tiene una asignación
    activa sobre un vehículo.
    """

    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT 1
            FROM usuario_vehiculo
            WHERE id_usuario = %s
              AND id_vehiculo = %s
              AND activo = 1
            LIMIT 1
            """,
            (id_usuario, vehiculo_id)
        )

        return cursor.fetchone() is not None


def puede_acceder_seccion(
    conn,
    usuario,
    vehiculo,
    codigo_permiso,
    permiso_vehiculo=None
):
    """
    Comprueba permisos para consultar información
    complementaria de un vehículo.
    """

    id_empresa = vehiculo.get("id_empresa")

    if AuthorizationService.verificar_permiso(
        usuario,
        codigo_permiso
    ):
        return True

    if id_empresa is None:
        return False

    if not AuthorizationService.verificar_permiso(
        usuario,
        codigo_permiso,
        id_empresa
    ):
        return False

    if AuthorizationService.usuario_tiene_rol_empresa(
        conn,
        usuario["id_usuario"],
        id_empresa,
        "ADMIN_EMPRESA"
    ):
        return True

    if permiso_vehiculo is None:
        return tiene_asignacion_activa(
            conn,
            usuario["id_usuario"],
            vehiculo["id_vehiculo"]
        )

    return AuthorizationService.verificar_asignacion_vehiculo(
        conn,
        usuario["id_usuario"],
        vehiculo["id_vehiculo"],
        permiso_vehiculo
    )


# =========================================================
# 1. CREAR VEHÍCULO
# =========================================================

@router.post(
    "",
    status_code=status.HTTP_201_CREATED
)
def crear_vehiculo(
    data: VehiculoCreate,
    usuario: dict = Depends(get_current_user)
):

    with DatabaseManager.get_connection() as conn:

        try:

            validar_empresa_creacion(
                conn,
                usuario,
                data.id_empresa
            )

            validar_modelo(
                conn,
                data.id_modelo,
                data.modelo
            )

            repo = StoredProcedureRepository(conn)

            nuevo_id = repo.sp_crear_vehiculo(
                data.nombre,
                data.modelo,
                data.descripcion,
                data.microcontrolador
            )

            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE vehiculos
                    SET id_empresa = %s,
                        id_modelo = %s
                    WHERE id_vehiculo = %s
                    """,
                    (
                        data.id_empresa,
                        data.id_modelo,
                        nuevo_id
                    )
                )

                if cursor.rowcount != 1:
                    raise HTTPException(
                        status_code=500,
                        detail="No fue posible asociar el vehículo"
                    )

            conn.commit()

            return {
                "id_vehiculo": nuevo_id,
                "id_empresa": data.id_empresa,
                "id_modelo": data.id_modelo,
                "mensaje": "Vehículo creado correctamente"
            }

        except Exception:
            conn.rollback()
            raise


# =========================================================
# 2. LISTAR VEHÍCULOS AUTORIZADOS
# =========================================================

@router.get("")
def listar_vehiculos(
    usuario: dict = Depends(get_current_user)
):

    with DatabaseManager.get_connection() as conn:

        # Acceso global
        if AuthorizationService.verificar_permiso(
            usuario,
            "vehiculos.ver"
        ):

            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT *
                    FROM vehiculos
                    WHERE activo = 1
                    ORDER BY id_vehiculo
                    """
                )

                return cursor.fetchall()

        # Acceso empresarial
        empresas = usuario.get(
            "permisos_por_empresa",
            {}
        )

        ids_empresas = []

        for id_empresa, permisos in empresas.items():

            if "vehiculos.ver" not in permisos:
                continue

            id_empresa = int(id_empresa)

            if AuthorizationService.usuario_pertenece_empresa(
                conn,
                usuario["id_usuario"],
                id_empresa
            ):
                ids_empresas.append(id_empresa)

        if not ids_empresas:
            return []

        placeholders = ", ".join(
            ["%s"] * len(ids_empresas)
        )

        consulta = f"""
            SELECT DISTINCT v.*
            FROM vehiculos v

            INNER JOIN empresas e
                ON e.id_empresa = v.id_empresa
               AND e.activo = 1

            WHERE v.activo = 1
              AND v.id_empresa IN ({placeholders})

              AND (
                    EXISTS (
                        SELECT 1
                        FROM usuario_roles ur
                        INNER JOIN roles r
                            ON r.id_rol = ur.id_rol
                        WHERE ur.id_usuario = %s
                          AND ur.id_empresa = v.id_empresa
                          AND r.codigo = 'ADMIN_EMPRESA'
                          AND r.activo = 1
                    )

                    OR EXISTS (
                        SELECT 1
                        FROM usuario_vehiculo uv
                        WHERE uv.id_usuario = %s
                          AND uv.id_vehiculo = v.id_vehiculo
                          AND uv.activo = 1
                    )
              )

            ORDER BY v.id_vehiculo
        """

        parametros = (
            ids_empresas
            + [
                usuario["id_usuario"],
                usuario["id_usuario"]
            ]
        )

        with conn.cursor() as cursor:
            cursor.execute(
                consulta,
                parametros
            )

            return cursor.fetchall()


# =========================================================
# 3. CONSULTAR VEHÍCULO
# =========================================================

@router.get("/{vehiculo_id}")
def obtener_vehiculo(
    vehiculo_id: int,
    usuario: dict = Depends(get_current_user)
):

    acceso = AuthorizationService.autorizar_vehiculo(
        usuario,
        vehiculo_id,
        "vehiculos.ver"
    )

    vehiculo = acceso["vehiculo"]

    with DatabaseManager.get_connection() as conn:

        # Verificar asignación individual
        if acceso["acceso"] == "vehiculo":

            if not tiene_asignacion_activa(
                conn,
                usuario["id_usuario"],
                vehiculo_id
            ):
                raise HTTPException(
                    status_code=403,
                    detail="No tienes asignación sobre este vehículo"
                )

        repo = StoredProcedureRepository(conn)

        resultado = repo.sp_obtener_vehiculo(
            vehiculo_id
        )

        if not resultado:
            raise HTTPException(
                status_code=404,
                detail="Vehículo no encontrado"
            )

        resultado["comandos"] = []
        resultado["estado"] = None
        resultado["demos"] = []

        # Comandos
        if puede_acceder_seccion(
            conn,
            usuario,
            vehiculo,
            "vehiculos.controlar",
            "control"
        ):

            resultado["comandos"] = (
                repo.sp_obtener_comandos_vehiculo(
                    vehiculo_id
                )
            )

        # Estado
        if puede_acceder_seccion(
            conn,
            usuario,
            vehiculo,
            "vehiculos.monitorear",
            "monitoreo"
        ):

            resultado["estado"] = (
                repo.sp_obtener_estado(
                    vehiculo_id
                )
            )

        # Demostraciones
        if puede_acceder_seccion(
            conn,
            usuario,
            vehiculo,
            "demos.ver"
        ):

            resultado["demos"] = (
                repo.sp_obtener_demos(
                    vehiculo_id
                )
            )

        return resultado


# =========================================================
# 4. ACTUALIZAR VEHÍCULO
# =========================================================

@router.put("/{vehiculo_id}")
def actualizar_vehiculo(
    vehiculo_id: int,
    data: VehiculoUpdate,
    usuario: dict = Depends(get_current_user)
):

    acceso = AuthorizationService.autorizar_vehiculo(
        usuario,
        vehiculo_id,
        "vehiculos.editar"
    )

    with DatabaseManager.get_connection() as conn:

        try:

            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id_vehiculo, id_modelo
                    FROM vehiculos
                    WHERE id_vehiculo = %s
                      AND activo = 1
                    """,
                    (vehiculo_id,)
                )

                existente = cursor.fetchone()

            if not existente:
                raise HTTPException(
                    status_code=404,
                    detail="Vehículo no encontrado o inactivo"
                )

            # Conservar relación actual si no se envía id_modelo
            id_modelo_actualizado = (
                data.id_modelo
                if "id_modelo" in data.model_fields_set
                else existente["id_modelo"]
            )

            validar_modelo(
                conn,
                id_modelo_actualizado,
                data.modelo
            )

            repo = StoredProcedureRepository(conn)

            repo.sp_actualizar_vehiculo(
                vehiculo_id,
                data.nombre,
                data.modelo,
                data.descripcion,
                data.microcontrolador,
                True
            )

            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE vehiculos
                    SET id_modelo = %s
                    WHERE id_vehiculo = %s
                    """,
                    (
                        id_modelo_actualizado,
                        vehiculo_id
                    )
                )

            conn.commit()

            return {
                "id_vehiculo": vehiculo_id,
                "id_empresa": acceso["vehiculo"]["id_empresa"],
                "id_modelo": id_modelo_actualizado,
                "mensaje": "Vehículo actualizado correctamente"
            }

        except Exception:
            conn.rollback()
            raise


# =========================================================
# 5. DESACTIVAR VEHÍCULO (BORRADO LÓGICO)
# =========================================================

@router.delete("/{vehiculo_id}")
def desactivar_vehiculo(
    vehiculo_id: int,
    usuario: dict = Depends(get_current_user)
):

    AuthorizationService.autorizar_vehiculo(
        usuario,
        vehiculo_id,
        "vehiculos.desactivar"
    )

    with DatabaseManager.get_connection() as conn:

        try:

            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE vehiculos
                    SET activo = 0
                    WHERE id_vehiculo = %s
                      AND activo = 1
                    """,
                    (vehiculo_id,)
                )

                if cursor.rowcount == 0:
                    raise HTTPException(
                        status_code=404,
                        detail="Vehículo no encontrado o ya inactivo"
                    )

            conn.commit()

            return {
                "id_vehiculo": vehiculo_id,
                "mensaje": "Vehículo desactivado correctamente",
                "tipo": "borrado_logico"
            }

        except Exception:
            conn.rollback()
            raise
