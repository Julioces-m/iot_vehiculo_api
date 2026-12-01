
from fastapi import HTTPException, status

from app.database import DatabaseManager


class AuthorizationService:

    # =========================================================
    # 1. VERIFICAR PERMISOS GENERALES
    # =========================================================

    @staticmethod
    def verificar_permiso(
        usuario: dict,
        codigo_permiso: str,
        id_empresa: int = None
    ) -> bool:

        # Permisos globales
        permisos_globales = usuario.get(
            "permisos_globales", []
        )

        if codigo_permiso in permisos_globales:
            return True

        # Permisos por empresa
        if id_empresa is None:
            return False

        permisos_empresa = usuario.get(
            "permisos_por_empresa", {}
        )

        permisos = permisos_empresa.get(
            str(id_empresa),
            permisos_empresa.get(id_empresa, [])
        )

        return codigo_permiso in permisos

    # =========================================================
    # 2. VERIFICAR EMPRESA ACTIVA
    # =========================================================

    @staticmethod
    def verificar_empresa_activa(
        conn,
        id_empresa: int
    ) -> dict:

        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    id_empresa,
                    nombre,
                    activo
                FROM empresas
                WHERE id_empresa = %s
                """,
                (id_empresa,)
            )

            empresa = cursor.fetchone()

        if not empresa:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Empresa no encontrada"
            )

        if not empresa["activo"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="La empresa se encuentra inactiva"
            )

        return empresa

    # =========================================================
    # 3. OBTENER Y VALIDAR VEHÍCULO
    # =========================================================

    @staticmethod
    def obtener_vehiculo(
        conn,
        vehiculo_id: int
    ) -> dict:

        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    id_vehiculo,
                    nombre,
                    modelo,
                    descripcion,
                    microcontrolador,
                    id_empresa,
                    activo
                FROM vehiculos
                WHERE id_vehiculo = %s
                """,
                (vehiculo_id,)
            )

            vehiculo = cursor.fetchone()

        if not vehiculo:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Vehículo no encontrado"
            )

        if not vehiculo["activo"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="El vehículo se encuentra inactivo"
            )

        return vehiculo

    # =========================================================
    # 4. VERIFICAR PERTENENCIA A EMPRESA
    # =========================================================

    @staticmethod
    def usuario_pertenece_empresa(
        conn,
        id_usuario: int,
        id_empresa: int
    ) -> bool:

        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT 1
                FROM usuario_empresa
                WHERE id_usuario = %s
                  AND id_empresa = %s
                  AND activo = 1
                LIMIT 1
                """,
                (id_usuario, id_empresa)
            )

            return cursor.fetchone() is not None

    # =========================================================
    # 5. VERIFICAR ROL EMPRESARIAL
    # =========================================================

    @staticmethod
    def usuario_tiene_rol_empresa(
        conn,
        id_usuario: int,
        id_empresa: int,
        codigo_rol: str
    ) -> bool:

        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT 1
                FROM usuario_roles ur
                INNER JOIN roles r
                    ON r.id_rol = ur.id_rol
                WHERE ur.id_usuario = %s
                  AND ur.id_empresa = %s
                  AND r.codigo = %s
                  AND r.activo = 1
                LIMIT 1
                """,
                (
                    id_usuario,
                    id_empresa,
                    codigo_rol
                )
            )

            return cursor.fetchone() is not None

    # =========================================================
    # 6. VERIFICAR ASIGNACIÓN INDIVIDUAL DE VEHÍCULO
    # =========================================================

    @staticmethod
    def verificar_asignacion_vehiculo(
        conn,
        id_usuario: int,
        vehiculo_id: int,
        permiso_vehiculo: str
    ) -> bool:

        permisos_validos = {
            "control": "puede_controlar",
            "monitoreo": "puede_monitorear",
            "historial": "puede_ver_historial",
            "demos": "puede_ejecutar_demos"
        }

        columna = permisos_validos.get(
            permiso_vehiculo
        )

        if not columna:
            raise ValueError(
                "Tipo de permiso de vehículo no válido"
            )

        consulta = f"""
            SELECT 1
            FROM usuario_vehiculo
            WHERE id_usuario = %s
              AND id_vehiculo = %s
              AND activo = 1
              AND {columna} = 1
            LIMIT 1
        """

        with conn.cursor() as cursor:
            cursor.execute(
                consulta,
                (id_usuario, vehiculo_id)
            )

            return cursor.fetchone() is not None

    # =========================================================
    # 7. AUTORIZAR OPERACIONES SOBRE VEHÍCULOS
    # =========================================================

    
    @staticmethod
    def autorizar_vehiculo(
        usuario: dict,
        vehiculo_id: int,
        codigo_permiso: str,
        permiso_vehiculo: str = None,
        id_empresa_solicitada: int = None
    ) -> dict:

        id_usuario = usuario.get("id_usuario")

        if not id_usuario:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Usuario autenticado inválido"
            )

        with DatabaseManager.get_connection() as conn:

            # 1. Obtener vehículo y comprobar que esté activo
            vehiculo = AuthorizationService.obtener_vehiculo(
                conn,
                vehiculo_id
            )

            id_empresa = vehiculo.get("id_empresa")

            # 2. Comprobar permiso global
            tiene_permiso_global = (
                AuthorizationService.verificar_permiso(
                    usuario,
                    codigo_permiso
                )
            )

            # 3. Vehículos sin empresa:
            # solamente pueden ser administrados globalmente
            if id_empresa is None:

                if id_empresa_solicitada is not None:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="El vehículo no pertenece a una empresa"
                    )

                if tiene_permiso_global:
                    return {
                        "vehiculo": vehiculo,
                        "empresa": None,
                        "acceso": "global"
                    }

                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="El vehículo no está asignado a una empresa"
                )

            # 4. Validar empresa solicitada
            if (
                id_empresa_solicitada is not None
                and id_empresa_solicitada != id_empresa
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="El vehículo no pertenece a la empresa solicitada"
                )

            # 5. Validar empresa activa
            empresa = AuthorizationService.verificar_empresa_activa(
                conn,
                id_empresa
            )

            # 6. SUPERADMIN con permiso global
            if tiene_permiso_global:
                return {
                    "vehiculo": vehiculo,
                    "empresa": empresa,
                    "acceso": "global"
                }

            # 7. Validar membresía empresarial
            pertenece = AuthorizationService.usuario_pertenece_empresa(
                conn,
                id_usuario,
                id_empresa
            )

            if not pertenece:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="No tienes acceso a esta empresa"
                )

            # 8. Validar permiso empresarial
            tiene_permiso = AuthorizationService.verificar_permiso(
                usuario,
                codigo_permiso,
                id_empresa
            )

            if not tiene_permiso:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="No tienes permiso para realizar esta operación"
                )

            # 9. Verificar administrador empresarial
            es_admin = AuthorizationService.usuario_tiene_rol_empresa(
                conn,
                id_usuario,
                id_empresa,
                "ADMIN_EMPRESA"
            )

            if es_admin:
                return {
                    "vehiculo": vehiculo,
                    "empresa": empresa,
                    "acceso": "empresa"
                }

            # 10. Operadores y clientes:
            # necesitan asignación individual
            if permiso_vehiculo:

                tiene_asignacion = (
                    AuthorizationService.verificar_asignacion_vehiculo(
                        conn,
                        id_usuario,
                        vehiculo_id,
                        permiso_vehiculo
                    )
                )

                if not tiene_asignacion:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="No tienes acceso autorizado a este vehículo"
                    )

            return {
                "vehiculo": vehiculo,
                "empresa": empresa,
                "acceso": "vehiculo"
            }

