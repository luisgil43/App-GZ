import base64
import binascii
from io import BytesIO

from django.core.exceptions import ValidationError
from PIL import Image


MENSAJE_FIRMA_VACIA = "Dibuja tu firma en el recuadro antes de guardarla."


def decodificar_firma_png(data_url):
    if not data_url:
        raise ValidationError(MENSAJE_FIRMA_VACIA)

    prefijo = "data:image/png;base64,"
    if not data_url.startswith(prefijo):
        raise ValidationError("La firma debe ser una imagen PNG válida.")

    try:
        contenido = base64.b64decode(data_url[len(prefijo):], validate=True)
        with Image.open(BytesIO(contenido), formats=["PNG"]) as imagen:
            firma = imagen.convert("RGBA")
    except (binascii.Error, OSError, ValueError, Image.DecompressionBombError) as error:
        raise ValidationError("La firma debe ser una imagen PNG válida.") from error

    fondo = Image.new("RGBA", firma.size, "white")
    fondo.alpha_composite(firma)
    if fondo.convert("RGB").getextrema() == ((255, 255),) * 3:
        raise ValidationError(MENSAJE_FIRMA_VACIA)

    return contenido
