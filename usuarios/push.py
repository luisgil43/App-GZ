import logging
import os
import re
from datetime import timedelta
from hashlib import sha256

import requests
from django.apps import apps
from django.contrib.auth.decorators import login_required
from django.contrib.auth.signals import user_logged_out
from django.db import transaction
from django.db.models.signals import m2m_changed, pre_save, post_save
from django.dispatch import receiver
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .models import AvisoPush, DispositivoPush

logger = logging.getLogger(__name__)
EXPO_PUSH = "https://exp.host/--/api/v2/push/"
AVISOS = {
    "asignacion": ("Nueva asignación", "Tienes una nueva asignación en Miltel."),
    "liquidacion": ("Nueva liquidación", "Tienes una liquidación disponible en Miltel."),
}


def huella_sesion(request):
    clave = request.session.session_key
    return sha256(clave.encode()).hexdigest() if clave else None


@login_required
@require_POST
@never_cache
def registrar_dispositivo(request):
    from operaciones.views import _mobile_assignment_allowed

    sesion = huella_sesion(request)
    if not sesion or not request.user.is_active or not _mobile_assignment_allowed(request):
        return JsonResponse({"message": "Tu sesión móvil no está activa."}, status=403)

    if request.POST.get("accion") == "retirar":
        DispositivoPush.objects.filter(usuario=request.user, sesion=sesion).delete()
        return JsonResponse({"ok": True})

    plataforma = request.POST.get("plataforma")
    token = request.POST.get("token", "")
    if plataforma not in {"ios", "android"} or not re.fullmatch(r"(?:Exponent|Expo)PushToken\[[A-Za-z0-9_-]{1,120}\]", token):
        return JsonResponse({"message": "El registro de notificaciones no es válido."}, status=400)

    with transaction.atomic():
        # Reasignar el token descarta los avisos que quedaron pendientes de la sesión anterior.
        DispositivoPush.objects.filter(token=token).exclude(usuario=request.user, sesion=sesion).delete()
        DispositivoPush.objects.filter(usuario=request.user, sesion=sesion, plataforma=plataforma).exclude(token=token).delete()
        DispositivoPush.objects.update_or_create(token=token, defaults={
            "usuario": request.user, "sesion": sesion, "plataforma": plataforma,
            "vence": request.session.get_expiry_date(),
        })
    return JsonResponse({"ok": True})


@receiver(user_logged_out, dispatch_uid="retirar_dispositivo_push")
def retirar_al_salir(sender, request, user, **kwargs):
    if request is not None and user is not None and (sesion := huella_sesion(request)):
        DispositivoPush.objects.filter(usuario=user, sesion=sesion).delete()


def programar(tipo, usuarios, referencia, using=None):
    usuarios = tuple(usuarios)
    def encolar():
        ahora = timezone.now()
        ids = DispositivoPush.objects.using(using).filter(
            usuario_id__in=usuarios, usuario__is_active=True, vence__gt=ahora,
        ).values_list("pk", flat=True)
        AvisoPush.objects.using(using).bulk_create([
            AvisoPush(dispositivo_id=pk, tipo=tipo, referencia=referencia, proximo_intento=ahora)
            for pk in ids
        ])
    # No enviar desde la petición ni antes de que la publicación quede confirmada.
    if usuarios:
        transaction.on_commit(encolar, using=using, robust=True)


def conectar_eventos():
    servicio = apps.get_model("operaciones", "ServicioCotizado")
    liquidacion = apps.get_model("liquidaciones", "Liquidacion")
    m2m_changed.connect(asignacion_publicada, sender=servicio.trabajadores_asignados.through, dispatch_uid="push_asignacion")
    pre_save.connect(leer_pdf_anterior, sender=liquidacion, dispatch_uid="push_pdf_anterior")
    post_save.connect(liquidacion_publicada, sender=liquidacion, dispatch_uid="push_liquidacion")


def asignacion_publicada(sender, instance, action, reverse, pk_set, using, **kwargs):
    if action == "post_add" and pk_set:
        if reverse:
            for servicio_id in pk_set:
                programar("asignacion", [instance.pk], servicio_id, using)
        else:
            programar("asignacion", pk_set, instance.pk, using)


def leer_pdf_anterior(sender, instance, raw, using, update_fields, **kwargs):
    instance._push_pdf_anterior = None
    if not raw and instance.pk and (update_fields is None or "archivo_pdf_liquidacion" in update_fields):
        instance._push_pdf_anterior = sender.objects.using(using).filter(pk=instance.pk).values_list(
            "archivo_pdf_liquidacion", flat=True,
        ).first()


def liquidacion_publicada(sender, instance, raw, using, update_fields, **kwargs):
    if raw or (update_fields is not None and "archivo_pdf_liquidacion" not in update_fields):
        return
    if instance.archivo_pdf_liquidacion and instance.archivo_pdf_liquidacion.name != instance._push_pdf_anterior:
        programar("liquidacion", [instance.tecnico_id], instance.pk, using)


def publicar_pendientes():
    ahora = timezone.now()
    vencidos = DispositivoPush.objects.filter(vence__lte=ahora)
    vencidos.delete()
    ids = list(AvisoPush.objects.filter(proximo_intento__lte=ahora).order_by("proximo_intento", "pk").values_list("pk", flat=True)[:100])
    cabeceras = {"Accept": "application/json"}
    if acceso := os.getenv("GZ_EXPO_PUSH_ACCESS_TOKEN"):
        cabeceras["Authorization"] = f"Bearer {acceso}"

    with requests.Session() as http:
        http.headers.update(cabeceras)
        for pk in ids:
            aviso = AvisoPush.objects.select_related("dispositivo__usuario").filter(pk=pk).first()
            if not aviso or not AvisoPush.objects.filter(pk=pk, proximo_intento__lte=ahora).update(
                proximo_intento=timezone.now() + timedelta(minutes=2)
            ):
                continue
            try:
                procesar_aviso(http, aviso)
            except (requests.RequestException, ValueError, KeyError, TypeError):
                reintentar_aviso(aviso)


def procesar_aviso(http, aviso):
    if not aviso.dispositivo.usuario.is_active or not sigue_disponible(aviso):
        aviso.delete()
        return

    if aviso.ticket:
        respuesta = http.post(EXPO_PUSH + "getReceipts", json={"ids": [aviso.ticket]}, timeout=8)
        respuesta.raise_for_status()
        resultado = respuesta.json()["data"].get(aviso.ticket)
        if resultado is None:
            reintentar_aviso(aviso)
            return
    else:
        titulo, texto = AVISOS[aviso.tipo]
        respuesta = http.post(EXPO_PUSH + "send", json={
            "to": aviso.dispositivo.token, "title": titulo, "body": texto,
            "data": {"tipo": aviso.tipo}, "sound": "default", "channelId": "avisos", "ttl": 86400,
        }, timeout=8)
        respuesta.raise_for_status()
        resultado = respuesta.json()["data"]
        if resultado["status"] == "ok":
            AvisoPush.objects.filter(pk=aviso.pk).update(
                ticket=resultado["id"], intentos=0, proximo_intento=timezone.now() + timedelta(minutes=15),
            )
            return

    if resultado["status"] != "ok":
        codigo = resultado.get("details", {}).get("error")
        if codigo == "DeviceNotRegistered":
            DispositivoPush.objects.filter(pk=aviso.dispositivo_id).delete()
            return
        if codigo == "MessageRateExceeded":
            if aviso.ticket:
                AvisoPush.objects.filter(pk=aviso.pk).update(ticket="")
            reintentar_aviso(aviso)
            return
        logger.warning("Expo rechazó el aviso móvil %s (%s).", aviso.pk, codigo)
    aviso.delete()


def sigue_disponible(aviso):
    usuario_id = aviso.dispositivo.usuario_id
    if aviso.tipo == "asignacion":
        return apps.get_model("operaciones", "ServicioCotizado").objects.filter(
            pk=aviso.referencia, trabajadores_asignados=usuario_id,
        ).exists()
    return apps.get_model("liquidaciones", "Liquidacion").objects.filter(
        pk=aviso.referencia, tecnico_id=usuario_id,
    ).exclude(archivo_pdf_liquidacion__isnull=True).exclude(archivo_pdf_liquidacion="").exists()


def reintentar_aviso(aviso):
    intentos = aviso.intentos + 1
    if intentos >= 8:
        logger.warning("Se agotaron los reintentos del aviso móvil %s.", aviso.pk)
        aviso.delete()
        return
    minutos = 15 if aviso.ticket else min(30, 2 ** intentos)
    AvisoPush.objects.filter(pk=aviso.pk).update(
        intentos=intentos, proximo_intento=timezone.now() + timedelta(minutes=minutos),
    )
