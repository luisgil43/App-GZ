from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db.models import F
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from .models import IntentoCorreo, Notificacion


ASUNTOS = {
    "contacto": "Nuevo contacto comercial",
    "cotizaciones": "Nueva solicitud de cotización",
    "postulacion": "Nueva postulación laboral",
}


def enviar_aviso(aviso, base_url):
    if not Notificacion.objects.filter(pk=aviso.pk, estado__in=["Pendiente", "Fallido"]).update(
        estado="Enviando", intentos=F("intentos") + 1, actualizado=timezone.now()
    ):
        return
    solicitud = aviso.solicitud
    asunto = "Recibimos tu solicitud" if aviso.confirmacion else ASUNTOS[solicitud.tipo]
    enlace = "" if aviso.confirmacion else base_url + reverse(
        "pagina_web:editar", args=[solicitud.tipo, solicitud.pk]
    )
    contexto = {"solicitud": solicitud, "asunto": asunto, "enlace": enlace}
    try:
        correo = EmailMultiAlternatives(
            f"MILTEL - {asunto}",
            f"{asunto}. Referencia {solicitud.referencia}. {enlace}",
            settings.DEFAULT_FROM_EMAIL, [aviso.destino],
            reply_to=[] if aviso.confirmacion else [solicitud.correo],
            connection=get_connection(timeout=5),
        )
        correo.attach_alternative(render_to_string("pagina_web/correo.html", contexto), "text/html")
        if correo.send() != 1:
            raise RuntimeError("Envío sin confirmación")
    except Exception as error:
        estado, detalle = "Fallido", type(error).__name__
    else:
        estado, detalle = "Enviado", ""
    Notificacion.objects.filter(pk=aviso.pk).update(estado=estado, actualizado=timezone.now())
    IntentoCorreo.objects.create(notificacion=aviso, estado=estado, error=detalle)
