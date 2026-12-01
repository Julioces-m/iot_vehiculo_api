import asyncio
import hmac
import logging
import os
import ssl

from pathlib import Path

from websockets.asyncio.server import serve, ServerConnection
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response
from websockets.datastructures import Headers


SECURE_DIR = Path(r"C:\api_vehiculo\secrets\ws-bridge")

CERT_FILE = SECURE_DIR / "bridge_server_cert.pem"
KEY_FILE = SECURE_DIR / "bridge_server_key.pem"
SECRET_FILE = SECURE_DIR / "bridge_secret.txt"

BRIDGE_HOST = os.getenv("WS_BRIDGE_HOST", "127.0.0.1")
BRIDGE_PORT = int(os.getenv("WS_BRIDGE_PORT", "8001"))

UPSTREAM_URL = os.getenv(
    "WS_BRIDGE_UPSTREAM",
    "ws://127.0.0.1:8000/ws/vehiculos/1"
)

EXPECTED_PATH = "/ws/vehiculos/1"
SECRET_HEADER = "X-WS-Bridge-Secret"

MAX_MESSAGE_SIZE = 64 * 1024

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)

logger = logging.getLogger("vehicle_iot_ws_bridge")


def make_http_response(status, reason, message):
    body = message.encode("utf-8")

    headers = Headers([
        ("Content-Type", "text/plain; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
    ])

    return Response(status, reason, headers, body)


def load_bridge_secret():
    secret = SECRET_FILE.read_text(encoding="ascii").strip()

    if len(secret) < 64:
        raise RuntimeError("El secreto del puente no cumple la longitud requerida.")

    return secret


BRIDGE_SECRET = load_bridge_secret()


async def process_request(
    connection: ServerConnection,
    request
):
    if request.path != EXPECTED_PATH:
        logger.warning(
            "Ruta rechazada. Remote=%s",
            connection.remote_address
        )

        return make_http_response(
            404,
            "Not Found",
            "Ruta no disponible"
        )

    supplied = request.headers.get(SECRET_HEADER)

    if (
        not isinstance(supplied, str)
        or not hmac.compare_digest(supplied, BRIDGE_SECRET)
    ):
        logger.warning(
            "Handshake rechazado por autenticacion del puente. Remote=%s",
            connection.remote_address
        )

        return make_http_response(
            401,
            "Unauthorized",
            "Autenticacion del puente requerida"
        )

    logger.info(
        "Handshake TLS autorizado. Remote=%s",
        connection.remote_address
    )

    return None


async def relay(source, target):
    try:
        async for message in source:
            await target.send(message)

    except ConnectionClosed as exc:
        close_info = exc.rcvd or exc.sent

        if close_info is not None:
            try:
                await target.close(
                    code=close_info.code,
                    reason=close_info.reason[:123]
                )
            except Exception:
                pass

        raise


async def bridge_handler(client: ServerConnection):
    remote = client.remote_address

    try:
        async with connect(
            UPSTREAM_URL,
            proxy=None,
            open_timeout=10,
            ping_interval=20,
            ping_timeout=20,
            close_timeout=5,
            max_size=MAX_MESSAGE_SIZE,
        ) as upstream:

            logger.info(
                "Puente conectado a FastAPI. Remote=%s",
                remote
            )

            tasks = [
                asyncio.create_task(relay(client, upstream)),
                asyncio.create_task(relay(upstream, client)),
            ]

            done, pending = await asyncio.wait(
                tasks,
                return_when=asyncio.FIRST_COMPLETED
            )

            for task in pending:
                task.cancel()

            await asyncio.gather(
                *pending,
                return_exceptions=True
            )

            for task in done:
                try:
                    task.result()
                except ConnectionClosed as exc:
                    logger.info(
                        "Canal cerrado. Remote=%s Code=%s",
                        remote,
                        exc.code
                    )

    except ConnectionClosed as exc:
        logger.info(
            "Conexion terminada. Remote=%s Code=%s",
            remote,
            exc.code
        )

    except Exception:
        logger.exception(
            "Error en el puente WebSocket. Remote=%s",
            remote
        )

        try:
            await client.close(
                code=1011,
                reason="Backend interno no disponible"
            )
        except Exception:
            pass

    finally:
        logger.info(
            "Sesion del puente finalizada. Remote=%s",
            remote
        )


async def main():
    tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls_context.minimum_version = ssl.TLSVersion.TLSv1_2

    tls_context.load_cert_chain(
        certfile=str(CERT_FILE),
        keyfile=str(KEY_FILE)
    )

    logger.info("Certificado TLS cargado.")
    logger.info("Backend interno: %s", UPSTREAM_URL)
    logger.info(
        "Iniciando listener TLS en %s:%s",
        BRIDGE_HOST,
        BRIDGE_PORT
    )

    async with serve(
        bridge_handler,
        host=BRIDGE_HOST,
        port=BRIDGE_PORT,
        ssl=tls_context,
        process_request=process_request,
        compression=None,
        open_timeout=10,
        ping_interval=20,
        ping_timeout=20,
        close_timeout=5,
        max_size=MAX_MESSAGE_SIZE,
        server_header="Vehicle-IoT-WS-Bridge",
    ):
        logger.info("Puente TLS iniciado correctamente.")

        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Puente TLS detenido manualmente.")