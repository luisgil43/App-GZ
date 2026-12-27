import logging
from secrets import randbelow

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from usuarios.decoradores import rol_requerido

from .mobile import autorizacion_movil, evento_autorizacion, responder
from .models import AutorizacionDocumentacionLaboral, EntregaDocumentacionLaboral, RegistroHuellaLaboral


TEXTO_AUTORIZACION = (
    "Autorizo expresamente que los documentos derivados de mi relación laboral se "
    "confeccionen, procesen, firmen cuando corresponda y se remitan por medios "
    "electrónicos. Indico el correo personal verificado en esta pantalla para recibir "
    "automáticamente los ejemplares finales. Esta autorización se refiere a la "
    "modalidad de documentación y no equivale a firmar un documento en particular. "
    "Puedo retirar mi autorización para las entregas futuras y optar por soporte papel."
)
TEXTO_PAPEL = "Elijo recibir mi documentación laboral futura en soporte papel."
CLAVE_SESION = "rrhh_verificacion_correo_personal"
logger = logging.getLogger(__name__)


class CorreoPersonalForm(forms.Form):
    correo_personal = forms.EmailField(label="Correo electrónico personal")


class AutorizarDocumentacionForm(forms.Form):
    codigo = forms.RegexField(
        regex=r"\A[0-9]{6}\Z", label="Código de verificación",
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}),
        error_messages={
            "required": "Ingresa el código de verificación que te enviamos por correo.",
            "invalid": "El código debe tener exactamente 6 dígitos. Revisa el correo e ingrésalo nuevamente.",
        },
    )
    autorizo = forms.BooleanField(label="Autorizo expresamente la documentación laboral electrónica")


def _huella_codigo(trabajador_id, correo, codigo):
    return salted_hmac("rrhh-correo-personal", f"{trabajador_id}:{correo}:{codigo}", algorithm="sha256").hexdigest()


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@autorizacion_movil
def autorizacion_documental(request):
    if not getattr(settings, "RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA", False):
        if request.rrhh_movil:
            return responder({"deshabilitada": True}, 409 if request.method == "POST" else 200)
        if request.method == "POST":
            raise Http404
        return render(request, "rrhh/autorizacion_documental.html", {"deshabilitada": True})

    trabajador = request.user
    elecciones = AutorizacionDocumentacionLaboral.objects.filter(trabajador=trabajador)
    vigente = elecciones.first()
    correo_form = CorreoPersonalForm()
    autorizar_form = AutorizarDocumentacionForm()
    ahora = int(timezone.now().timestamp())
    pendiente = request.session.get(CLAVE_SESION)
    if pendiente and (pendiente["trabajador"] != trabajador.pk or pendiente["vence"] <= ahora):
        request.session.pop(CLAVE_SESION, None)
        pendiente = None

    if request.method == "POST":
        accion = request.POST.get("accion")
        if accion == "papel":
            if not vigente or vigente.modalidad != AutorizacionDocumentacionLaboral.Modalidad.PAPEL:
                elecciones.create(
                    trabajador=trabajador, modalidad=AutorizacionDocumentacionLaboral.Modalidad.PAPEL,
                    texto_aceptado=TEXTO_PAPEL,
                )
            request.session.pop(CLAVE_SESION, None)
            messages.success(request, "Preferencia de entrega en papel registrada.")
            return redirect("rrhh:autorizacion_documental")

        if accion == "enviar_codigo":
            correo_form = CorreoPersonalForm(request.POST)
            if correo_form.is_valid():
                if ahora - request.session.get("rrhh_ultimo_codigo", 0) < 60:
                    correo_form.add_error(None, "Espera un minuto antes de pedir otro código.")
                else:
                    correo = correo_form.cleaned_data["correo_personal"]
                    codigo = f"{randbelow(1000000):06d}"
                    request.session["rrhh_ultimo_codigo"] = ahora
                    try:
                        enviado = send_mail(
                            "Verifica tu correo personal en GZ Services",
                            f"Tu código de verificación es {codigo}. Vence en 10 minutos.",
                            settings.DEFAULT_FROM_EMAIL, [correo],
                        )
                    except Exception:
                        logger.warning("Falló el servicio de verificación de correo de RR. HH.")
                        enviado = 0
                    if enviado:
                        request.session[CLAVE_SESION] = {
                            "trabajador": trabajador.pk, "correo": correo, "vence": ahora + 600,
                            "huella": _huella_codigo(trabajador.pk, correo, codigo), "intentos": 0,
                        }
                        messages.info(request, "Enviamos un código a tu correo personal.")
                        return redirect("rrhh:autorizacion_documental")
                    correo_form.add_error(None, "No se pudo enviar el código. Inténtalo nuevamente.")

        if accion == "autorizar":
            autorizar_form = AutorizarDocumentacionForm(request.POST)
            if not pendiente:
                messages.error(request, "Solicita un nuevo código para verificar tu correo.")
            elif autorizar_form.is_valid():
                huella = _huella_codigo(trabajador.pk, pendiente["correo"], autorizar_form.cleaned_data["codigo"])
                if constant_time_compare(huella, pendiente["huella"]):
                    elecciones.create(
                        trabajador=trabajador, modalidad=AutorizacionDocumentacionLaboral.Modalidad.ELECTRONICA,
                        correo_personal=pendiente["correo"], texto_aceptado=TEXTO_AUTORIZACION,
                    )
                    request.session.pop(CLAVE_SESION, None)
                    messages.success(request, "Autorización expresa registrada. RR. HH. debe validar su respaldo contractual.")
                    return redirect("rrhh:autorizacion_documental")
                pendiente["intentos"] += 1
                if pendiente["intentos"] >= 5:
                    request.session.pop(CLAVE_SESION, None)
                    pendiente = None
                    messages.error(request, "Se agotaron los intentos. Solicita un nuevo código.")
                else:
                    request.session[CLAVE_SESION] = pendiente
                    autorizar_form.add_error("codigo", "El código ingresado es incorrecto.")

    if request.rrhh_movil:
        if request.method == "POST":
            errores = [str(error) for form in (correo_form, autorizar_form)
                       for lista in form.errors.values() for error in lista]
            errores.extend(str(aviso) for aviso in messages.get_messages(request))
            return responder({"message": " ".join(errores) or "La solicitud no es válida."}, 400)
        return responder({
            "deshabilitada": False,
            "pendiente": pendiente["correo"] if pendiente else None,
            "texto": TEXTO_AUTORIZACION,
            "historial": [evento_autorizacion(evento) for evento in elecciones],
        })
    return render(request, "rrhh/autorizacion_documental.html", {
        "vigente": vigente, "pendiente": pendiente, "correo_form": correo_form,
        "autorizar_form": autorizar_form, "texto_autorizacion": TEXTO_AUTORIZACION,
        "historial": elecciones,
    })


@login_required
@rol_requerido("admin", "rrhh")
@never_cache
@require_http_methods(["GET", "POST"])
def historial_autorizacion_documental(request, trabajador_id):
    if not getattr(settings, "RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA", False):
        raise Http404
    trabajador = get_object_or_404(get_user_model(), pk=trabajador_id)
    historial = AutorizacionDocumentacionLaboral.objects.filter(trabajador=trabajador).select_related("validada_por")
    vigente = historial.first()
    respaldos = EntregaDocumentacionLaboral.objects.filter(trabajador=trabajador, origen__startswith="contrato:")
    pendiente_respaldo = bool(
        vigente and vigente.modalidad == AutorizacionDocumentacionLaboral.Modalidad.ELECTRONICA
        and not vigente.habilita_entrega_electronica
    )
    if request.method == "POST":
        respaldo_id = request.POST.get("respaldo", "")
        if pendiente_respaldo and respaldo_id.isascii() and respaldo_id.isdigit() and len(respaldo_id) <= 18:
            respaldo = get_object_or_404(respaldos, pk=respaldo_id)
            if request.POST.get("confirmo_clausula") == "on":
                historial.filter(pk=vigente.pk, respaldo_contractual__isnull=True).update(
                    respaldo_contractual=respaldo, validada_por=request.user, validada_en=timezone.now(),
                )
                messages.success(request, "Respaldo contractual asociado a la autorización.")
        return redirect("rrhh:historial_autorizacion_documental", trabajador_id=trabajador.pk)
    mostrar_huella = settings.RRHH_REGISTRO_HUELLA_HABILITADO
    registros_huella = ()
    if mostrar_huella:
        registros_huella = RegistroHuellaLaboral.objects.filter(trabajador=trabajador).select_related("registrado_por").defer(
            "imagen_cifrada",
        ).order_by("-registrado_en", "-pk")
    return render(request, "rrhh/historial_autorizacion_documental.html", {
        "trabajador": trabajador,
        "historial": historial, "respaldos": respaldos, "pendiente_respaldo": pendiente_respaldo,
        "registros_huella": registros_huella, "mostrar_huella": mostrar_huella,
    })
