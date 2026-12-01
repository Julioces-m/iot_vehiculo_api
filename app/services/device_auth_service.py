
import hashlib
import secrets
from typing import Optional


class DeviceAuthService:

    @staticmethod
    def generar_token() -> str:
        """
        Genera una credencial aleatoria de alta entropía.
        El token original solo se entrega al momento de crearlo.
        """
        return secrets.token_urlsafe(32)

    @staticmethod
    def calcular_hash(token: str) -> str:
        """
        Calcula SHA-256 del token para almacenarlo en MySQL.
        """
        if not token or not isinstance(token, str):
            raise ValueError("El token del dispositivo es obligatorio")

        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def autenticar_dispositivo(
        conn,
        vehiculo_id: int,
        token: str
    ) -> Optional[dict]:
        """
        Comprueba que el dispositivo:
        - Exista.
        - Pertenezca al vehículo solicitado.
        - Tenga una credencial activa.
        - Esté asociado a un vehículo activo.

        Actualiza la fecha de última conexión cuando la
        autenticación es correcta.

        El llamador debe confirmar la transacción.
        """

        if not token or not isinstance(token, str):
            return None

        token_hash = DeviceAuthService.calcular_hash(token)

        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    d.id_dispositivo,
                    d.id_vehiculo,
                    d.nombre
                FROM dispositivos d
                INNER JOIN vehiculos v
                    ON v.id_vehiculo = d.id_vehiculo
                WHERE d.id_vehiculo = %s
                  AND d.token_hash = %s
                  AND d.activo = 1
                  AND v.activo = 1
                LIMIT 1
                """,
                (vehiculo_id, token_hash)
            )

            dispositivo = cursor.fetchone()

            if not dispositivo:
                return None

            cursor.execute(
                """
                UPDATE dispositivos
                SET ultima_conexion = CURRENT_TIMESTAMP
                WHERE id_dispositivo = %s
                """,
                (dispositivo["id_dispositivo"],)
            )

        return dispositivo
