
from getpass import getpass

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.auth.dependencies import get_current_user
from app.services.authorization_service import AuthorizationService


def probar_autorizacion():

    print("\n=== PRUEBA DE AUTORIZACIÓN ===")

    token = getpass("Introduce tu access_token: ").strip()

    if not token:
        print("ERROR: No se proporcionó el token")
        return

    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials=token
    )

    try:
        # 1. Validar JWT y recuperar usuario real
        usuario = get_current_user(credentials)

        print("\n1. AUTENTICACIÓN")
        print("Usuario:", usuario["id_usuario"])
        print("Correo:", usuario["correo"])
        print("Roles:", usuario["roles"])

        # 2. Comprobar permisos globales
        print("\n2. PERMISOS GLOBALES")
        print("vehiculos.ver:",
              "vehiculos.ver" in usuario["permisos_globales"])

        # 3. Autorizar vehículo existente
        resultado = AuthorizationService.autorizar_vehiculo(
            usuario=usuario,
            vehiculo_id=1,
            codigo_permiso="vehiculos.ver"
        )

        print("\n3. AUTORIZACIÓN DEL VEHÍCULO")
        print("ID:", resultado["vehiculo"]["id_vehiculo"])
        print("Nombre:", resultado["vehiculo"]["nombre"])
        print("Empresa:", resultado["empresa"])
        print("Tipo de acceso:", resultado["acceso"])

        print("\nPRUEBA COMPLETADA CORRECTAMENTE")

    except HTTPException as error:
        print("\nERROR HTTP:", error.status_code)
        print("Detalle:", error.detail)

    except Exception as error:
        print("\nERROR:", str(error))


if __name__ == "__main__":
    probar_autorizacion()

