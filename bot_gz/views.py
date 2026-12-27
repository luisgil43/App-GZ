# bot_gz/views.py

import json
import logging
import re
import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db.models import Q
from django.http import (HttpResponseBadRequest, HttpResponseForbidden,
                         JsonResponse)
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from usuarios.decoradores import rol_requerido

from .models import BotIntent, BotMessageLog
from .services import handle_telegram_update

logger = logging.getLogger(__name__)


# ========================
#  Webhook & health
# ========================

@require_GET
def telegram_health(request):
    """
    Endpoint simple para comprobar que la app está arriba.
    Útil para probar en navegador o monitores.
    """
    return JsonResponse({"ok": True, "detail": "bot-gz health ok"})


@csrf_exempt
@require_POST
def telegram_webhook(request):
    """
    Endpoint que recibe los updates reales desde Telegram.
    Aquí NO devolvemos texto al usuario, solo procesamos
    y respondemos 200 a Telegram.
    """
    try:
        raw_body = request.body.decode("utf-8")
        data = json.loads(raw_body)
    except json.JSONDecodeError:
        logger.warning("Webhook Telegram: JSON inválido")
        return HttpResponseBadRequest("Invalid JSON")

    try:
        handle_telegram_update(data)
    except Exception:
        # Nunca dejamos que explote hacia Telegram, solo log
        logger.exception("Error procesando update de Telegram")

    return JsonResponse({"ok": True})


# ========================
#  Helpers de permisos
# ========================

def _user_can_train_bot(user) -> bool:
    """
    Solo gente 'fuerte' puede ver la consola de entrenamiento.
    Ajusta esto si quieres incluir más roles.
    """
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    # Custom roles de tu app
    if getattr(user, "es_admin_general", False):
        return True
    if getattr(user, "es_rrhh", False):
        return True
    if getattr(user, "es_facturacion", False):
        return True
    return False


def _forbidden(request):
    return HttpResponseForbidden("No tienes permisos para entrenar el bot.")


# ========================
#  Consola de entrenamiento
# ========================


@login_required
def training_dashboard(request):
    """
    Vista principal de entrenamiento:
    - Lista únicamente mensajes recibidos del usuario.
    - Muestra los que el bot no entendió bien (fallback/error)
      o fueron marcados para entrenamiento.
    - Permite filtrar y acceder a una vista de edición por mensaje.
    """

    if not _user_can_train_bot(request.user):
        return _forbidden(request)

    # Filtros básicos
    status = request.GET.get("status", "").strip()
    intent_slug = request.GET.get("intent", "").strip()
    solo_entrenamiento = request.GET.get("solo_entrenamiento", "1") == "1"

    # Para entrenamiento solo interesan los mensajes escritos por el usuario.
    # Los mensajes "out" del bot se conservan como historial/auditoría,
    # pero no deben utilizarse como ejemplos de entrenamiento.
    logs = BotMessageLog.objects.filter(direccion="in").select_related(
        "usuario",
        "intent_detectado",
        "intent_corregido",
    )

    # Por defecto: solo los que necesitan entrenamiento
    if solo_entrenamiento:
        logs = logs.filter(
            Q(marcar_para_entrenamiento=True) | Q(status__in=["fallback", "error"])
        )

    if status:
        logs = logs.filter(status=status)

    if intent_slug:
        logs = logs.filter(
            Q(intent_detectado__slug=intent_slug)
            | Q(intent_corregido__slug=intent_slug)
        )

    logs = logs.order_by("-creado_en")[
        :200
    ]  # límite razonable para no explotar la página

    intents = BotIntent.objects.filter(activo=True).order_by("slug")

    ctx = {
        "logs": logs,
        "intents": intents,
        "status_actual": status,
        "intent_actual": intent_slug,
        "solo_entrenamiento": solo_entrenamiento,
    }
    return render(request, "bot_gz/training_dashboard.html", ctx)


@login_required
def training_edit_message(request, pk: int):
    """
    Vista detalle para corregir un mensaje concreto:
    - Ver texto original
    - Ver intent detectado
    - Asignar intent corregido
    - Marcar / desmarcar "para entrenamiento"
    """

    if not _user_can_train_bot(request.user):
        return _forbidden(request)

    msg = get_object_or_404(
        BotMessageLog.objects.select_related(
            "usuario",
            "intent_detectado",
            "intent_corregido",
        ),
        pk=pk,
    )

    intents = BotIntent.objects.filter(activo=True).order_by("slug")

    if request.method == "POST":
        intent_corregido_id = request.POST.get("intent_corregido") or ""
        marcar = request.POST.get("marcar_para_entrenamiento") == "on"

        if intent_corregido_id:
            try:
                intent_obj = BotIntent.objects.get(pk=intent_corregido_id)
                msg.intent_corregido = intent_obj
            except BotIntent.DoesNotExist:
                messages.error(request, "El intent seleccionado no existe.")
        else:
            msg.intent_corregido = None

        msg.marcar_para_entrenamiento = marcar
        msg.save(update_fields=["intent_corregido", "marcar_para_entrenamiento"])

        messages.success(request, "Mensaje actualizado para entrenamiento del bot.")
        return redirect("bot_gz:training_dashboard")

    ctx = {
        "msg": msg,
        "intents": intents,
    }
    return render(request, "bot_gz/training_edit_message.html", ctx)

@login_required(login_url='usuarios:login')
def activar_telegram(request):
    """
    Genera un enlace temporal para vincular Telegram.
    Solo admite cuentas activas de GZ SERVICES.
    """
    u = request.user

    from operaciones.views import _mobile_assignment_allowed, _mobile_assignment_request

    if _mobile_assignment_request(request):
        def responder(datos, status=200):
            respuesta = JsonResponse({"api": "gz-mobile-telegram-v1", **datos}, status=status)
            add_never_cache_headers(respuesta)
            patch_vary_headers(respuesta, ("Accept",))
            return respuesta

        if not u.is_active or not _mobile_assignment_allowed(request):
            return responder({"message": "Tu sesión de usuario no está activa."}, 403)
        bot = getattr(settings, "TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", bot):
            return responder({"message": "El bot de Telegram no está configurado."}, 503)
        vinculado = bool(u.telegram_activo and u.telegram_chat_id)
        if request.method == "GET":
            return responder({"bot": bot, "vinculado": vinculado})
        if request.method != "POST":
            return responder({"message": "Método no permitido."}, 405)

        from .services import crear_token_activacion_telegram

        token = crear_token_activacion_telegram(u)
        return responder({"enlace": f"https://t.me/{bot}?start={token}"})

    # TELEGRAM_SELF_ACTIVATION_V1
    if not u.is_active:
        messages.error(request, "Tu cuenta está desactivada.")
        return redirect("dashboard:inicio")

    bot_username = getattr(settings, "TELEGRAM_BOT_USERNAME", "").strip()
    if not bot_username:
        messages.error(request, "Falta configurar TELEGRAM_BOT_USERNAME en settings.")
        return redirect("dashboard:inicio")

    # TELEGRAM_PERSISTENT_ACTIVATION_V4
    from .services import crear_token_activacion_telegram

    token = crear_token_activacion_telegram(u)

    link = f"https://t.me/{bot_username}?start={token}"

    respuesta = render(request, "bot_gz/activar_telegram.html", {
        "telegram_link": link,
        "bot_username": bot_username,
    })

    add_never_cache_headers(respuesta)
    patch_vary_headers(respuesta, ("Accept",))
    return respuesta
