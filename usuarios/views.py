from usuarios.decoradores import rol_requerido
import logging
import time
from datetime import timedelta
from email.utils import formataddr
from functools import wraps

import pyotp
from axes.decorators import axes_dispatch
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.mail import EmailMultiAlternatives, send_mail
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.utils.timezone import now
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, requires_csrf_token
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from gz_services.utils.email_utils import enviar_correo_manual
from usuarios.models import FirmaRepresentanteLegal  # 👈 importa el modelo

from .models import Notificacion, TrustedDevice

...
from django.utils import timezone

TRUSTED_DEVICE_COOKIE_NAME = getattr(
    settings, "TRUSTED_DEVICE_COOKIE_NAME", "gz_trusted_device"
)
TRUSTED_DEVICE_DAYS = getattr(settings, "TRUSTED_DEVICE_DAYS", 30)

def _get_2fa_enforce_date():
    """
    Fecha en la que 2FA pasa a ser obligatorio (si está configurada).
    """
    return getattr(settings, "TWO_FACTOR_ENFORCE_DATE", None)


def _get_2fa_days_left():
    """
    Días que faltan para que 2FA sea obligatorio.
    Si no hay fecha configurada, retorna None.
    """
    enforce_date = _get_2fa_enforce_date()
    if not enforce_date:
        return None

    today = timezone.localdate()
    return (enforce_date - today).days


def _user_requires_2fa(user) -> bool:
    """
    Determina si el usuario debe completar la verificación 2FA al iniciar sesión.

    Reglas:
    - Antes de TWO_FACTOR_ENFORCE_DATE, no se solicita 2FA.
    - Si no existe una fecha configurada, no se solicita 2FA.
    - Solo se solicita a usuarios staff.
    - El usuario debe tener el 2FA activado.
    """
    enforce_date = _get_2fa_enforce_date()

    # Sin fecha configurada, no exigir 2FA
    if not enforce_date:
        return False

    # Antes de la fecha establecida, no exigir 2FA
    if timezone.localdate() < enforce_date:
        return False

    # Solo exigirlo a usuarios administrativos
    if not user.is_staff:
        return False

    # Solo puede verificarse si el usuario ya tiene 2FA configurado
    return bool(getattr(user, "two_factor_enabled", False))


def _has_valid_trusted_device(request, user) -> bool:
    token = request.COOKIES.get(TRUSTED_DEVICE_COOKIE_NAME)
    if not token:
        return False

    try:
        device = TrustedDevice.objects.get(user=user, token=token)
    except TrustedDevice.DoesNotExist:
        return False

    if not device.is_valid():
        return False

    device.last_used_at = timezone.now()
    device.save(update_fields=["last_used_at"])
    return True


def _create_trusted_device(request, user) -> TrustedDevice:
    import secrets

    token = secrets.token_urlsafe(32)
    expires_at = timezone.now() + timedelta(days=TRUSTED_DEVICE_DAYS)
    device = TrustedDevice.objects.create(
        user=user,
        token=token,
        expires_at=expires_at,
        user_agent=request.META.get("HTTP_USER_AGENT", "")[:255],
        ip_address=(request.META.get("REMOTE_ADDR") or None),
    )
    return device


def _verify_totp_code(user, code: str) -> bool:
    """
    Verifica el código TOTP enviado por el usuario.
    """
    if not getattr(user, "two_factor_secret", None):
        return False
    if not code:
        return False

    code = code.strip().replace(" ", "")
    if not code.isdigit():
        return False

    totp = pyotp.TOTP(user.two_factor_secret)
    # valid_window=1 acepta un paso hacia atrás/adelante
    return totp.verify(code, valid_window=1)


def _redirect_after_login(request, user):
    """
    Misma lógica que ya tenías en login_unificado, pero en helper reutilizable.
    - Usuarios sin rol o solo rol 'usuario' → dashboard normal.
    - Otros roles → pantalla de seleccionar rol.
    """
    roles_usuario = user.roles.all() if hasattr(user, "roles") else []

    if not roles_usuario or (
        len(roles_usuario) == 1 and roles_usuario[0].nombre in {"usuario", "coordinador"}
    ):
        # Igual que antes: usar LOGIN_REDIRECT_URL
        from django.shortcuts import redirect as _redirect
        return _redirect(settings.LOGIN_REDIRECT_URL)

    from django.shortcuts import redirect as _redirect
    return _redirect("usuarios:seleccionar_rol")


def two_factor_verify(request):
    """
    Paso intermedio del login cuando el usuario tiene 2FA activo
    y el dispositivo no está marcado como confiable.
    NO usar @login_required aquí, porque todavía no se ha hecho login()
    definitivo: venimos del login_unificado con un user pendiente en sesión.
    """
    pending_user_id = request.session.get("pending_2fa_user_id")
    if not pending_user_id:
        messages.error(
            request,
            "Tu sesión de verificación ha expirado. Por favor, inicia sesión de nuevo.",
        )
        return redirect("usuarios:login_unificado")

    UserModel = get_user_model()
    user = get_object_or_404(UserModel, pk=pending_user_id)

    if request.method == "POST":
        code = request.POST.get("code", "")
        remember_device = request.POST.get("remember_device") == "on"

        if not _verify_totp_code(user, code):
            messages.error(
                request, "El código de verificación no es válido. Inténtalo nuevamente."
            )
            return render(
                request,
                "usuarios/two_factor_verify.html",
                {"user": user},
            )

        backend_path = request.session.pop("pending_2fa_backend", None)
        next_url = request.session.pop("pending_2fa_next", None)
        request.session.pop("pending_2fa_user_id", None)

        if not backend_path:
            backend_path = settings.AUTHENTICATION_BACKENDS[0]

        login(request, user, backend=backend_path)

        # Definir primero el redirect final
        if next_url:
            response = redirect(next_url)
        else:
            response = _redirect_after_login(request, user)

        # Luego setear la cookie sobre ese mismo response
        if remember_device:
            device = _create_trusted_device(request, user)
            max_age = TRUSTED_DEVICE_DAYS * 24 * 60 * 60
            response.set_cookie(
                TRUSTED_DEVICE_COOKIE_NAME,
                device.token,
                max_age=max_age,
                secure=not settings.DEBUG,
                httponly=True,
                samesite="Lax",
                path="/",
            )

        return response

    return render(
        request,
        "usuarios/two_factor_verify.html",
        {"user": user},
    )


def axes_post_only(view_func):
    """
    Aplica Axes (bloqueo por intentos) solo a peticiones POST.
    Las GET pasan directo para poder mostrar el formulario sin bloquear.
    """
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if request.method.upper() == "POST":
            return axes_dispatch(view_func)(request, *args, **kwargs)
        return view_func(request, *args, **kwargs)

    return _wrapped

@login_required(login_url="usuarios:login_unificado")
def two_factor_setup(request):
    """
    Pantalla de seguridad:
      - Configurar y activar 2FA.
      - Listar dispositivos de confianza del usuario.
      - Permitir eliminar dispositivos de confianza.
    """
    user = request.user

    # Generar o recuperar el secreto TOTP del usuario
    secret = user.get_or_create_two_factor_secret()

    # Nombre que se muestra en la app de autenticación
    issuer_name = getattr(settings, "TWO_FACTOR_ISSUER_NAME", "GZ Services")

    # Crear URI para apps tipo Google Authenticator
    totp = pyotp.TOTP(secret)
    otp_uri = totp.provisioning_uri(name=user.username, issuer_name=issuer_name)

    # Dispositivos de confianza del usuario
    devices = user.trusted_devices.order_by("-created_at")

    if request.method == "POST":
        action = request.POST.get("action", "enable_2fa")

        if action == "enable_2fa":
            code = request.POST.get("code", "")
            if _verify_totp_code(user, code):
                user.two_factor_enabled = True
                user.save(update_fields=["two_factor_enabled"])
                messages.success(
                    request,
                    "El segundo factor de autenticación se ha activado correctamente en tu cuenta."
                )
                return redirect("usuarios:two_factor_setup")
            else:
                messages.error(
                    request,
                    "El código de verificación no es válido. Revisa tu aplicación de autenticación."
                )

        elif action == "delete_device":
            device_id = request.POST.get("device_id")
            try:
                device = TrustedDevice.objects.get(id=device_id, user=user)
                device.delete()
                messages.success(
                    request,
                    "El dispositivo de confianza ha sido eliminado."
                )
            except TrustedDevice.DoesNotExist:
                messages.error(
                    request,
                    "No se encontró el dispositivo de confianza seleccionado."
                )
            return redirect("usuarios:two_factor_setup")

    context = {
        "secret": secret,
        "otp_uri": otp_uri,
        "two_factor_enabled": getattr(user, "two_factor_enabled", False),
        "devices": devices,
    }
    return render(request, "usuarios/two_factor_setup.html", context)


@requires_csrf_token
def csrf_error_view(request, reason=""):
    # No exponemos detalles de 'reason' al usuario final
    messages.error(
        request, "Tu sesión ha expirado o no es válida. Vuelve a iniciar sesión.")
    return redirect('usuarios:login_unificado')


logger = logging.getLogger("usuarios")


def _client_ip(request):
    xff = (request.META.get("HTTP_X_FORWARDED_FOR")
           or "").split(",")[0].strip()
    return xff or request.META.get("REMOTE_ADDR") or ""


def ratelimit(key_prefix: str, limit: int, window_sec: int):
    """
    Decorador sencillo de rate-limit por IP + ruta (cache-based).
    Ej.: @ratelimit("recover", limit=5, window_sec=300) -> 5 intentos/5min.
    """
    def deco(view):
        def _wrapped(request, *args, **kwargs):
            mobile_login = key_prefix == "login" and request.headers.get("Accept") == "application/vnd.gz-services.mobile-login+json"
            if mobile_login and (
                request.method != "POST" or request.POST.get("action") in {"select", "logout"}
            ):
                return view(request, *args, **kwargs)
            ip = _client_ip(request)
            key = f"rl:{key_prefix}:{ip}"
            hits = cache.get(key, 0)
            if hits >= limit:
                logger.warning(
                    "RATE_LIMIT key=%s ip=%s hits=%s", key, ip, hits)
                if mobile_login:
                    from django.http import JsonResponse
                    return JsonResponse({"api": "gz-mobile-login-v2", "code": "rate_limited"}, status=429)
                # Responder igual que flujo normal para no dar pistas
                messages.error(
                    request, "Demasiadas solicitudes. Intenta más tarde.")
                # Evita loops: redirige a la propia vista o al login según caso
                if key_prefix.startswith("recover"):
                    return redirect('usuarios:recuperar_contraseña')
                return redirect('usuarios:login_unificado')
            cache.set(key, hits + 1, timeout=window_sec)
            return view(request, *args, **kwargs)
        return _wrapped
    return deco


def no_autorizado_view(request):
    return render(request, 'usuarios/no_autorizado.html', status=403)


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def subir_firma_representante(request):
    from django import forms
    from liquidaciones.firmas import decodificar_firma_png
    from rrhh.models import RegistroHuellaLaboral

    firma_actual = FirmaRepresentanteLegal.objects.select_related("representante").order_by("-fecha_subida", "-pk").first()
    usuarios = get_user_model().objects.filter(is_active=True).order_by("first_name", "last_name", "pk")
    representante = firma_actual.representante if firma_actual else None

    if request.method == "POST":
        try:
            seleccionado = forms.ModelChoiceField(queryset=usuarios).clean(request.POST.get("representante"))
        except ValidationError:
            messages.error(request, "Selecciona la cuenta del representante legal.")
            return redirect(request.path)

        if request.POST.get("accion") == "vincular":
            actualizado = firma_actual and FirmaRepresentanteLegal.objects.filter(
                pk=firma_actual.pk, representante__isnull=True,
            ).exclude(archivo="").update(representante=seleccionado)
            if actualizado:
                messages.success(request, "Cuenta vinculada a la firma existente.")
            else:
                messages.error(request, "Para cambiar el representante legal, registra su nueva firma.")
            return redirect(request.path)

        try:
            content = ContentFile(decodificar_firma_png(request.POST.get("firma_digital")))
            firma = FirmaRepresentanteLegal(fecha_subida=timezone.now(), representante=seleccionado)
            firma.archivo.save("firma.png", content, save=True)
        except ValidationError as error:
            messages.error(request, error.message)
        except Exception:
            logging.getLogger(__name__).exception("No se pudo guardar la firma del representante legal.")
            messages.error(request, "No se pudo guardar la firma del representante legal.")
        else:
            messages.success(request, "Firma del representante legal guardada correctamente.")
        return redirect(request.path)

    puede_gestionar_huella = (
        (request.user.es_admin_general or request.user.es_rrhh)
        and settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA
        and settings.RRHH_REGISTRO_HUELLA_HABILITADO
    )
    huella_vigente = bool(puede_gestionar_huella and representante and RegistroHuellaLaboral.objects.filter(
        trabajador=representante, revocado_en__isnull=True, vence_el__gte=timezone.localdate(),
    ).exists())

    return render(request, 'usuarios/subir_firma_representante.html', {
        'usuarios_representante': usuarios,
        'firma_actual': firma_actual,
        'firma_sin_vincular': bool(firma_actual and firma_actual.archivo and not representante),
        'puede_gestionar_huella': puede_gestionar_huella,
        'representante': representante,
        'huella_vigente': huella_vigente,
    })


User = get_user_model()


@never_cache
@csrf_protect
@sensitive_post_parameters('email')
@require_http_methods(["GET", "POST"])
@ratelimit("recover", limit=5, window_sec=300)
def recuperar_contraseña(request):
    es_admin_param = request.GET.get('admin') == 'true'

    if request.method == 'POST':
        email = (request.POST.get('email') or "").strip()
        usuario = User.objects.filter(email__iexact=email).first()

        # Generamos respuesta SIEMPRE igual (anti-enumeración)
        generic_ok_redirect = redirect('usuarios:confirmacion_envio')

        if not email:
            messages.error(request, "Ingresa un correo válido.")
            return redirect('usuarios:recuperar_contraseña')

        if usuario:
            try:
                es_admin = usuario.is_staff or usuario.is_superuser or es_admin_param
                token = get_random_string(64)
                cache.set(
                    f"token_recuperacion_{usuario.id}", token, timeout=3600)

                # Construye URL pública sin .replace()
                reset_url = request.build_absolute_uri(
                    reverse('usuarios:resetear_contraseña',
                            args=[usuario.id, token])
                )

                asunto = 'Recuperación de contraseña - Plataforma GZ'
                text_content = f"""Hola {usuario.get_full_name() or usuario.username},

Has solicitado recuperar tu contraseña.
Haz clic en el siguiente enlace para crear una nueva:

{reset_url}

Si no solicitaste este correo, simplemente ignóralo.
"""

                html_content = render_to_string('usuarios/correo_recuperacion.html', {
                    'usuario': usuario,
                    'reset_url': reset_url
                })

                resultado = enviar_correo_manual(
                    destinatario=email,
                    asunto=asunto,
                    cuerpo_texto=text_content,
                    cuerpo_html=html_content
                )

                logger.info("PWD_RESET_MAIL_SENT user=%s ip=%s ok=%s",
                            usuario.pk, _client_ip(request), bool(resultado))
            except Exception as e:
                # No exponemos detalles al usuario (anti-inform leakage)
                logger.exception(
                    "PWD_RESET_ERROR email=%s ip=%s err=%s", email, _client_ip(request), str(e))

        # Mensaje genérico siempre
        messages.success(
            request, 'Si el correo existe, te enviamos un enlace para cambiar la clave.')
        return generic_ok_redirect

    return render(request, 'usuarios/recuperar_contraseña.html')


def _mobile_login(request):
    from django.http import JsonResponse
    from django.middleware.csrf import get_token
    from django.utils.crypto import constant_time_compare

    pending_key = "mobile_login_pending"
    verified_key = "mobile_login_verified"

    def response(status=200, **data):
        return JsonResponse({"api": "gz-mobile-login-v2", **data}, status=status)

    def modes(user):
        if not user.is_authenticated or not user.is_active:
            return []
        can_user, can_admin = _portal_access(user)
        return [mode for mode, allowed in (("user", can_user), ("admin", can_admin)) if allowed]

    def state():
        user = request.user
        options = modes(user) if request.session.get(verified_key) == user.pk else []
        mode = request.session.get("mobile_access_mode")
        return response(
            csrfToken=get_token(request),
            username=user.get_username() if options else None,
            modes=options,
            mode=mode if mode in options else None,
        )

    def complete(user, backend=None, remember=False):
        login(request, user, backend=backend)
        request.user = user
        request.session[verified_key] = user.pk
        options = modes(user)
        if len(options) == 1:
            request.session["ui_mode"] = options[0]
            request.session["mobile_access_mode"] = options[0]
        else:
            request.session.pop("ui_mode", None)
            request.session.pop("mobile_access_mode", None)
        result = state()
        if remember:
            device = _create_trusted_device(request, user)
            result.set_cookie(
                TRUSTED_DEVICE_COOKIE_NAME, device.token,
                max_age=TRUSTED_DEVICE_DAYS * 24 * 60 * 60,
                secure=request.is_secure(), httponly=True, samesite="Lax", path="/",
            )
        return result

    if request.method != "POST":
        return state()

    action = request.POST.get("action")
    if action == "logout":
        logout(request)
        return state()

    if action == "select":
        options = modes(request.user) if request.session.get(verified_key) == request.user.pk else []
        mode = request.POST.get("mode")
        if mode not in options:
            return response(403, code="portal_access_required")
        request.session["ui_mode"] = mode
        request.session["mobile_access_mode"] = mode
        return state()

    if action == "verify":
        pending = request.session.get(pending_key)
        if not pending or time.time() >= pending["expires"]:
            request.session.pop(pending_key, None)
            return response(409, code="challenge_expired")
        user = get_user_model().objects.filter(pk=pending["user"]).first()
        if not user or not modes(user) or not constant_time_compare(
            pending["auth_hash"], user.get_session_auth_hash()
        ):
            request.session.pop(pending_key, None)
            return response(409, code="challenge_expired")
        if not _verify_totp_code(user, request.POST.get("code", "")):
            pending["attempts"] += 1
            if pending["attempts"] >= 5:
                request.session.pop(pending_key, None)
                return response(409, code="challenge_expired")
            request.session[pending_key] = pending
            return response(401, code="invalid_code")
        request.session.pop(pending_key, None)
        return complete(user, pending["backend"], request.POST.get("remember") == "1")

    request.session.pop(pending_key, None)
    form = AuthenticationForm(request, data=request.POST)
    if not form.is_valid():
        return response(401, code="invalid_credentials")

    user = form.get_user()
    if not modes(user):
        return response(403, code="portal_access_required")
    if _user_requires_2fa(user) and not _has_valid_trusted_device(request, user):
        logout(request)
        request.session.cycle_key()
        request.session[pending_key] = {
            "user": user.pk,
            "backend": user.backend,
            "auth_hash": user.get_session_auth_hash(),
            "expires": time.time() + 300,
            "attempts": 0,
        }
        return response(202, code="two_factor_required")

    return complete(user)


@never_cache
@csrf_protect
@sensitive_post_parameters('password')
@require_http_methods(["GET", "POST", "HEAD"])
@ratelimit("login", limit=10, window_sec=60)
@axes_post_only
def login_unificado(request):
    """
    Login centralizado GZ:
      1) Valida usuario + password (AuthenticationForm + Axes + ratelimit).
      2) Si el usuario NO requiere 2FA → login normal + redirect según rol.
      3) Si requiere 2FA:
         - Si tiene dispositivo confiable válido → login normal.
         - Si no → guarda user_id y backend en sesión y redirige a two_factor_verify.
    """
    if request.headers.get("Accept") == "application/vnd.gz-services.mobile-login+json":
        return _mobile_login(request)

    if request.user.is_authenticated:
        # Usuario ya logueado: lo mandamos a donde corresponda
        return _redirect_after_login(request, request.user)

    # ¿se pidió captcha? (si luego quieres engancharlo tras 3 intentos fallidos,
    # aquí puedes añadir la lógica para mostrarlo / validarlo)

    if request.method == 'POST':
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()

            # ----- 2FA obligatorio para staff con 2FA activado -----
            if _user_requires_2fa(user) and not _has_valid_trusted_device(request, user):
                # Guardamos en sesión el usuario pendiente de 2FA
                request.session["pending_2fa_user_id"] = user.pk

                # Guardar también el backend con el que se autenticó
                backend_path = getattr(user, "backend", None)
                if backend_path:
                    request.session["pending_2fa_backend"] = backend_path

                # Respetar ?next=
                next_url = request.GET.get("next") or request.POST.get("next")
                if next_url:
                    request.session["pending_2fa_next"] = next_url

                messages.info(
                    request,
                    "Por seguridad, debes introducir el código de verificación de tu aplicación de autenticación."
                )
                return redirect("usuarios:two_factor_verify")

            # ----- SIN 2FA requerido o dispositivo ya confiable -----
            login(request, user)

            logger.info(
                f"LOGIN_OK user={user.username}, "
                f"is_staff={user.is_staff}, is_superuser={user.is_superuser}, "
                f"roles={[r.nombre for r in user.roles.all()] if hasattr(user, 'roles') else []}"
            )

            return _redirect_after_login(request, user)
        else:
            logger.warning(
                "LOGIN_FAIL username=%s, errores=%s",
                request.POST.get('username'),
                form.errors
            )
            messages.error(request, "Credenciales inválidas.")
    else:
        form = AuthenticationForm(request)

    # Info para mostrar aviso de "2FA pronto obligatorio"
    days_left = _get_2fa_days_left()
    enforce_date = _get_2fa_enforce_date()

    context = {
        "form": form,
        "two_factor_days_left": days_left,
        "two_factor_enforce_date": enforce_date,
    }
    return render(request, 'usuarios/login.html', context)


from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render


def _portal_access(u):
    admin_role_names = {
        "admin", "pm", "supervisor", "rrhh", "prevencion",
        "logistica", "subcontrato", "facturacion", "flota", "bodeguero"
    }

    # ✅ Perfil usuario: SOLO si tiene rol 'usuario' (o superuser)
    can_user = u.es_usuario or u.tiene_rol("coordinador")

    # ✅ Perfil admin: si tiene cualquiera de los roles admin (o superuser)
    can_admin = bool(
        u.is_superuser or u.roles.filter(nombre__in=admin_role_names).exists()
    )

    return can_user, can_admin


@login_required
def seleccionar_rol(request):
    can_user, can_admin = _portal_access(request.user)

    # ------------------------------------------------------------------
    # ✅ REGLA NUEVA: si NO tiene ambos perfiles, NO preguntamos.
    # ------------------------------------------------------------------
    if not (can_user and can_admin):
        # Guardar modo en sesión para que tu middleware lo respete (si aplica)
        if can_admin and not can_user:
            request.session["ui_mode"] = "admin"
            return redirect("/dashboard_admin/index/")
        if can_user and not can_admin:
            request.session["ui_mode"] = "user"
            return redirect("/dashboard/")
        # Si llega aquí: no tiene ni usuario ni admin
        messages.error(request, "No tienes un rol válido para ingresar.")
        return redirect("usuarios:no_autorizado")

    # ------------------------------------------------------------------
    # ✅ Solo si tiene ambos perfiles, mostramos selector
    # ------------------------------------------------------------------
    if request.method == "POST":
        opcion = (request.POST.get("opcion") or "").strip().lower()

        if opcion == "usuario":
            request.session["ui_mode"] = "user"
            return redirect("/dashboard/")

        if opcion == "admin":
            request.session["ui_mode"] = "admin"
            return redirect("/dashboard_admin/index/")

        messages.error(request, "Opción inválida.")
        return redirect("usuarios:seleccionar_rol")

    # GET -> render selector (tiene ambos)
    return render(request, "usuarios/seleccionar_rol.html", {
        "can_user": can_user,
        "can_admin": can_admin,
    })

@login_required
@require_POST
@csrf_protect
def session_activity(request):
    if request.user_panel_session:
        timestamp = int(time.time())
        request.session.setdefault("login_time", timestamp)
        request.session["last_activity"] = timestamp
    return HttpResponse(status=204)


@login_required
def marcar_notificacion_como_leida(request, pk):
    notificacion = get_object_or_404(Notificacion, pk=pk, usuario=request.user)
    notificacion.leido = True
    notificacion.save()
    logger.info("NOTIF_READ user=%s notif=%s ip=%s",
                request.user.pk, notificacion.pk, _client_ip(request))

    if notificacion.url:
        return redirect(notificacion.url)

    if request.user.is_superuser or request.user.roles.filter(
        nombre__in=['admin', 'rrhh', 'pm', 'prevencion',
                    'logistica', 'flota', 'subcontrato', 'facturacion']
    ).exists():
        return redirect('dashboard_admin:inicio_admin')

    return redirect('dashboard:inicio_tecnico')


@never_cache
@csrf_protect
@sensitive_post_parameters('nueva', 'confirmar')
@require_http_methods(["GET", "POST"])
@ratelimit("reset", limit=10, window_sec=600)
def resetear_contraseña(request, usuario_id, token):
    usuario = User.objects.filter(id=usuario_id).first()
    token_guardado = cache.get(f"token_recuperacion_{usuario_id}")
    ip = _client_ip(request)

    if not usuario or token != token_guardado:
        logger.warning(
            "PWD_RESET_TOKEN_INVALID user_id=%s ip=%s", usuario_id, ip)
        messages.error(
            request, "El enlace de recuperación no es válido o ha expirado.")
        return redirect('usuarios:recuperar_contraseña')

    if request.method == 'POST':
        nueva = (request.POST.get('nueva') or "")
        confirmar = (request.POST.get('confirmar') or "")

        if nueva != confirmar:
            messages.error(request, "Las contraseñas no coinciden.")
        elif len(nueva) < 8:
            messages.error(
                request, "La nueva contraseña debe tener al menos 8 caracteres.")
        else:
            try:
                usuario.set_password(nueva)
                usuario.save()
                cache.delete(f"token_recuperacion_{usuario_id}")
                logger.info("PWD_RESET_OK user=%s ip=%s", usuario.pk, ip)
                messages.success(
                    request, "Tu contraseña fue actualizada con éxito.")
                return redirect('usuarios:login_unificado')
            except Exception as e:
                logger.exception(
                    "PWD_RESET_SAVE_ERROR user=%s ip=%s err=%s", usuario.pk, ip, str(e))
                messages.error(
                    request, "No se pudo actualizar la contraseña. Intenta más tarde.")

    return render(request, 'usuarios/resetear_contraseña.html', {'usuario': usuario})
