import logging
from hashlib import sha256

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from usuarios.decoradores import rol_requerido
from liquidaciones.models import Liquidacion

from .entrega_documental import enviar_ejemplar, enviar_pdf_archivado, leer_pdf_laboral, registrar_ejemplar
from .models import AutorizacionDocumentacionLaboral, ContratoTrabajo, EntregaDocumentacionLaboral


logger = logging.getLogger(__name__)
Estado = EntregaDocumentacionLaboral.Estado
MENSAJE_REENVIO = "Reenvío del ejemplar archivado al correo personal autorizado."


def _verificar_disponibilidad():
    if not settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA:
        raise Http404


@login_required
@rol_requerido("admin", "rrhh")
@never_cache
@require_http_methods(["GET", "POST"])
def entrega_contrato(request, contrato_id):
    _verificar_disponibilidad()
    contrato = get_object_or_404(ContratoTrabajo.objects.select_related("tecnico", "tipo_documento_laboral"), pk=contrato_id)
    tipo = contrato.tipo_documento_laboral
    puede_emitir = bool(contrato.archivo and not (tipo and tipo.cierra_relacion_laboral))
    return _gestionar_entregas(
        request, origen=f"contrato:{contrato.pk}", trabajador=contrato.tecnico,
        titulo=str(tipo) if tipo else "Documento laboral",
        volver_url=reverse("rrhh:contratos_trabajo"),
        archivo=contrato.archivo if puede_emitir else None,
        pdf_url=reverse("rrhh:ver_contrato", args=[contrato.pk]),
    )


@login_required
@rol_requerido("admin", "rrhh")
@never_cache
@require_http_methods(["GET", "POST"])
def entrega_liquidacion(request, liquidacion_id):
    _verificar_disponibilidad()
    liquidacion = get_object_or_404(Liquidacion.objects.select_related("tecnico"), pk=liquidacion_id)
    return _gestionar_entregas(
        request, origen=f"liquidacion:{liquidacion.pk}", trabajador=liquidacion.tecnico,
        titulo="Liquidación de remuneraciones", volver_url=reverse("liquidaciones:admin_lista"),
        archivo=liquidacion.pdf_firmado or liquidacion.archivo_pdf_liquidacion,
        pdf_url=reverse(
            "liquidaciones:ver_pdf_firmado_admin" if liquidacion.pdf_firmado else "liquidaciones:ver_pdf_admin",
            args=[liquidacion.pk],
        ),
        confirmacion="Confirmo que el PDF es el comprobante final que se entrega junto con el pago.",
        gestionar_reenvio=True, rectificaciones=liquidacion.rectificaciones.select_related("responsable"),
    )


def _gestionar_entregas(
    request, *, origen, trabajador, titulo, volver_url, archivo=None, pdf_url="",
    confirmacion="Confirmo que este es el ejemplar final y que contiene todas las firmas requeridas.",
    gestionar_reenvio=False, rectificaciones=None,
):
    entregas = EntregaDocumentacionLaboral.objects.filter(
        origen=origen, trabajador=trabajador,
    ).select_related("consentimiento")
    ultima_rectificacion = rectificaciones.first() if rectificaciones is not None else None
    entregas_vigentes = entregas.filter(registrada_en__gte=ultima_rectificacion.fecha) if ultima_rectificacion else entregas
    ejemplar_actual = None
    if gestionar_reenvio and archivo and entregas.exists():
        try:
            huella = sha256(leer_pdf_laboral(archivo)).hexdigest()
            ejemplar_actual = entregas_vigentes.filter(sha256=huella).first()
        except Exception:
            logger.warning("No se pudo comprobar el ejemplar vigente de %s.", origen)

    vigente = None
    if ejemplar_actual and ejemplar_actual.estado == Estado.ENVIADO:
        vigente = AutorizacionDocumentacionLaboral.objects.filter(trabajador=trabajador).first()
    correo_reenvio = (
        vigente.correo_personal if vigente and vigente.habilita_entrega_electronica
        and vigente.pk == ejemplar_actual.consentimiento_id else ""
    )
    if request.method == "POST":
        accion = request.POST.get("accion")
        if accion == "emitir":
            if ejemplar_actual:
                messages.info(request, "El ejemplar actual ya está registrado. Consulta su estado de entrega.")
            elif not archivo:
                messages.error(request, "Este documento requiere un flujo de entrega separado.")
            elif request.POST.get("confirmacion") == "on":
                try:
                    entrega = registrar_ejemplar(
                        trabajador=trabajador, responsable=request.user, origen=origen,
                        titulo=titulo, archivo=archivo,
                    )
                    if entrega.estado == Estado.PENDIENTE:
                        enviar_ejemplar(entrega)
                    messages.success(request, "Ejemplar registrado. Revisa el estado de entrega.")
                except ValueError as error:
                    messages.error(request, str(error))
                except Exception:
                    logger.warning("No se pudo registrar el ejemplar del documento %s.", origen)
                    messages.error(request, "No se pudo registrar el ejemplar. Inténtalo nuevamente.")
        elif accion == "reenviar":
            if not correo_reenvio or request.POST.get("entrega_id") != str(ejemplar_actual.pk):
                messages.error(request, "El ejemplar actual requiere una autorización electrónica vigente para reenviarse al correo original.")
            else:
                try:
                    reenviado = enviar_pdf_archivado(ejemplar_actual, correo_reenvio)
                except Exception:
                    logger.warning("No se pudo reenviar el ejemplar laboral %s.", ejemplar_actual.pk)
                    reenviado = False
                if reenviado:
                    LogEntry.objects.create(
                        user=request.user, content_type=ContentType.objects.get_for_model(ejemplar_actual),
                        object_id=str(ejemplar_actual.pk), object_repr=ejemplar_actual.titulo[:200],
                        action_flag=CHANGE, change_message=MENSAJE_REENVIO,
                    )
                    messages.success(request, "Copia reenviada al proveedor de correo.")
                else:
                    messages.error(request, "No se pudo reenviar la copia. Puedes volver a intentarlo.")
        elif accion in {"reintentar", "papel"}:
            entrega = get_object_or_404(entregas_vigentes, pk=request.POST.get("entrega_id"))
            if accion == "reintentar":
                enviar_ejemplar(entrega)
            else:
                constancia = request.POST.get("constancia", "").strip()
                if 0 < len(constancia) <= 2000:
                    entregas.filter(pk=entrega.pk, estado=Estado.PAPEL).update(
                        estado=Estado.PAPEL_ENTREGADO, constancia_papel=constancia,
                        entregada_papel_en=timezone.now(), papel_registrado_por=request.user,
                    )
                else:
                    messages.error(request, "Ingresa una constancia de entrega de hasta 2.000 caracteres.")
        return redirect(request.path)

    ultimo_reenvio = None
    if ejemplar_actual and ejemplar_actual.estado == Estado.ENVIADO:
        ultimo_reenvio = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(ejemplar_actual),
            object_id=str(ejemplar_actual.pk), action_flag=CHANGE, change_message=MENSAJE_REENVIO,
        ).select_related("user").first()

    return render(request, "rrhh/entrega_contrato.html", {
        "trabajador": trabajador, "titulo": titulo, "entregas": entregas,
        "rectificaciones": rectificaciones, "ultima_rectificacion": ultima_rectificacion,
        "puede_emitir": bool(archivo) and ejemplar_actual is None, "volver_url": volver_url, "pdf_url": pdf_url,
        "confirmacion": confirmacion,
        "ejemplar_actual": ejemplar_actual, "correo_reenvio": correo_reenvio, "ultimo_reenvio": ultimo_reenvio,
    })


@login_required
@never_cache
@require_safe
def descargar_ejemplar_laboral(request, pk):
    _verificar_disponibilidad()
    entregas = EntregaDocumentacionLaboral.objects.all()
    if not (request.user.es_admin_general or request.user.es_rrhh):
        entregas = entregas.filter(trabajador=request.user)
    entrega = get_object_or_404(entregas, pk=pk)
    return FileResponse(entrega.ejemplar.open("rb"), as_attachment=True, filename="documento-laboral.pdf")
