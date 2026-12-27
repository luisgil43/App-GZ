from functools import wraps

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers, patch_vary_headers


def responder(datos, status=200):
    respuesta = JsonResponse({"api": "gz-mobile-rrhh-v1", **datos}, status=status)
    add_never_cache_headers(respuesta)
    patch_vary_headers(respuesta, ("Accept",))
    return respuesta


def autorizacion_movil(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        from operaciones.views import _mobile_assignment_allowed, _mobile_assignment_request

        request.rrhh_movil = _mobile_assignment_request(request)
        if request.rrhh_movil and not _mobile_assignment_allowed(request):
            return responder({"message": "Tu sesión de usuario no está activa."}, 403)
        try:
            respuesta = view(request, *args, **kwargs)
        except Http404:
            if not request.rrhh_movil:
                raise
            return responder({"message": "El documento solicitado no está disponible."}, 404)
        patch_vary_headers(respuesta, ("Accept",))
        if not request.rrhh_movil or isinstance(respuesta, JsonResponse):
            return respuesta

        avisos = list(messages.get_messages(request))
        if respuesta.status_code in (301, 302):
            destino = respuesta.get("Location")
            siguiente = {
                reverse("rrhh:autorizacion_documental"): "autorizaciones",
                reverse("liquidaciones:registrar_firma"): "firma",
            }.get(destino)
            bloqueo = any(aviso.level >= messages.WARNING for aviso in avisos)
            if siguiente and request.method == "GET":
                return responder({"siguiente": siguiente, "message": str(avisos[-1]) if avisos else ""})
            if bloqueo or request.method == "GET" or not any(aviso.level >= messages.SUCCESS for aviso in avisos):
                return responder({"message": str(avisos[-1]) if avisos else "El documento no está disponible."}, 409)
            return responder({"message": str(avisos[-1]) if avisos else "Operación registrada."})
        if respuesta.status_code >= 400:
            return responder({"message": "No se pudo completar la operación. Revisa el documento o contacta a RR. HH."}, respuesta.status_code)
        return respuesta

    return wrapper


def fecha(valor, formato="%d/%m/%Y %H:%M"):
    return timezone.template_localtime(valor).strftime(formato) if valor else None


def evento_autorizacion(evento):
    return {
        "id": evento.pk, "modalidad": evento.modalidad, "nombre": evento.get_modalidad_display(),
        "correo": evento.correo_personal, "habilitada": evento.habilita_entrega_electronica,
        "texto": evento.texto_aceptado, "fecha": fecha(evento.registrada_en, "%d/%m/%Y %H:%M:%S"),
        "validada": fecha(evento.validada_en),
        "validador": (evento.validada_por.get_full_name() or evento.validada_por.username) if evento.validada_por else None,
        "respaldo": reverse("rrhh:descargar_ejemplar_laboral", args=[evento.respaldo_contractual_id])
        if evento.habilita_entrega_electronica else None,
    }


def contrato(doc):
    tipo = doc.tipo_documento_laboral
    if tipo and tipo.cierra_relacion_laboral:
        estado = "Cierre laboral"
    elif tipo and not tipo.afecta_vigencia and not tipo.genera_alerta_vencimiento:
        estado = "Archivado"
    else:
        estado = {"vigente": "Vigente", "por_vencer": "Por vencer", "vencido": "Vencido"}.get(doc.status_code, "Indefinido")
    termino = ("Cierre programado" if doc.cierre_programado else "No aplica" if tipo and tipo.cierra_relacion_laboral
               else doc.fecha_termino.isoformat() if doc.fecha_termino else "Indefinido")
    return {
        "id": doc.pk, "tipo": tipo.nombre if tipo else "Contrato de trabajo",
        "inicio": doc.fecha_inicio.isoformat() if doc.fecha_inicio else None,
        "termino": termino, "estado": estado, "activo": doc.activo, "observacion": doc.observacion,
        "dias": doc.dias_restantes if estado == "Por vencer" else None,
        "archivo": reverse("rrhh:descargar_contrato", args=[doc.pk]) if doc.archivo else None,
    }
