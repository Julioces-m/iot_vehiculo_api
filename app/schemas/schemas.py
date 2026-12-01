from enum import IntEnum
from typing import Optional
from pydantic import BaseModel, Field


class ComandoMovimiento(IntEnum):
    AVANZAR = 1
    RETROCEDER = 2
    GIRAR_IZQUIERDA = 3
    GIRAR_DERECHA = 4
    SUBIR_BRAZO = 5
    BAJAR_BRAZO = 6
    ABRIR_PALA = 7
    CERRAR_PALA = 8
    DETENER = 11
    LUZ = 9
    SONIDO = 10



class VehiculoBase(BaseModel):
    nombre: str = Field(
        ...,
        min_length=1,
        max_length=80,
        json_schema_extra={"example": "Excavadora IoT"}
    )
    modelo: str = Field(
        ...,
        max_length=80,
        json_schema_extra={"example": "Modelo X"}
    )
    descripcion: Optional[str] = Field(
        None,
        max_length=255,
        json_schema_extra={
            "example": "Vehículo de construcción controlado por ESP8266"
        }
    )
    microcontrolador: str = Field(
        ...,
        max_length=50,
        json_schema_extra={"example": "ESP8266"}
    )


class VehiculoCreate(VehiculoBase):
    id_empresa: Optional[int] = Field(None, gt=0)
    id_modelo: Optional[int] = Field(None, gt=0)



class VehiculoUpdate(VehiculoBase):
    id_modelo: Optional[int] = Field(None, gt=0)


class ComandoBase(BaseModel):
    nombre: str = Field(..., min_length=1, max_length=60)
    codigo: int
    descripcion: Optional[str] = Field(None, max_length=255)


class ComandoCreate(ComandoBase):
    id_vehiculo: int = Field(..., gt=0)


class ComandoUpdate(ComandoBase):
    activo: Optional[bool] = None


class MovimientoEjecutarRequest(BaseModel):
    comando: ComandoMovimiento = Field(
        ...,
        description="Código numérico del comando (1: AVANZAR, 2: RETROCEDER, 3: GIRAR_IZQUIERDA, 4: GIRAR_DERECHA, 5: SUBIR_BRAZO, 6: BAJAR_BRAZO, 7: ABRIR_PALA, 8: CERRAR_PALA, 9: DETENER)",
        json_schema_extra={"example": 1},
    )
    origen: Optional[str] = Field(
        "ThunderClient", json_schema_extra={"example": "ThunderClient"}
    )


class DemoBase(BaseModel):
    id_vehiculo: int
    nombre: str
    descripcion: str
    activa: bool = True


class MovimientoDemoCreate(BaseModel):
    id_comando: int = Field(..., gt=0, json_schema_extra={"example": 1})
    orden: int = Field(..., gt=0, json_schema_extra={"example": 1})
    duracion_ms: int = Field(..., gt=0, json_schema_extra={"example": 1000})
    pausa_ms: int = Field(..., ge=0, json_schema_extra={"example": 500})

class DispositivoCreate(BaseModel):
    id_vehiculo: int = Field(..., gt=0)
    nombre: str = Field(..., min_length=1, max_length=100)