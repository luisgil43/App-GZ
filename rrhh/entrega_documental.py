import logging
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.mail import EmailMessage
from django.db import connections, transaction
from django.db.models import CharField, Exists, OuterRef, Value
from django.db.models.functions import Cast, Concat
from django.utils import timezone

from .models import AutorizacionDocumentacionLaboral, EntregaDocumentacionLaboral


logger = logging.getLogger(__name__)
MAX_BYTES_CORREO = 15 * 1024 * 1024
Estado = EntregaDocumentacionLaboral.Estado
envios_en_segundo_plano = ThreadPoolExecutor(max_workers=2, thread_name_prefix="envio-laboral")


def leer_pdf_laboral(archivo):
    with archivo.open("rb") as entrada:
        contenido = entrada.read(MAX_BYTES_CORREO + 1)
    if len(contenido) > MAX_BYTES_CORREO:
        raise ValueError("El PDF supera los 15 MB admitidos en este flujo de envío.")
    if not contenido.startswith(b"%PDF-"):
        raise ValueError("El ejemplar debe ser un PDF.")
    return contenido


def registrar_ejemplar(*, trabajador, responsable, origen, titulo, archivo,
                       sha256_documento_suscrito="", declaracion_firma="", consentimiento_requerido=None):
    contenido = leer_pdf_laboral(archivo)
    huella = sha256(contenido).hexdigest()
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=trabajador.pk)
        existentes = EntregaDocumentacionLaboral.objects.filter(
            trabajador=trabajador, origen=origen, sha256=huella,
        )
        entrega = existentes.first()
        if entrega is not None:
            return entrega

        consentimiento = AutorizacionDocumentacionLaboral.objects.filter(trabajador=trabajador).first()
        if consentimiento_requerido is not None and (
            consentimiento is None or consentimiento.pk != consentimiento_requerido
        ):
            raise ValueError("La autorización documental cambió antes de completar la firma.")
        electronica = consentimiento and consentimiento.habilita_entrega_electronica
        entrega = EntregaDocumentacionLaboral(
            trabajador=trabajador, autorizado_por=responsable, origen=origen,
            titulo=titulo[:200], sha256=huella, consentimiento=consentimiento,
            sha256_documento_suscrito=sha256_documento_suscrito, declaracion_firma=declaracion_firma,
            estado=Estado.PENDIENTE if electronica else Estado.PAPEL,
        )
        entrega.ejemplar.save("documento-laboral.pdf", ContentFile(contenido), save=False)
        try:
            entrega.save()
        except Exception:
            try:
                entrega.ejemplar.delete(save=False)
            except Exception:
                logger.warning("No se pudo limpiar un ejemplar laboral sin registro.")
            raise
    return entrega


def _entregas_sin_rectificacion_posterior():
    from liquidaciones.models import RectificacionLiquidacion

    posteriores = RectificacionLiquidacion.objects.annotate(
        origen_entrega=Concat(Value("liquidacion:"), Cast("liquidacion_id", CharField())),
    ).filter(origen_entrega=OuterRef("origen"), fecha__gt=OuterRef("registrada_en"))
    return EntregaDocumentacionLaboral.objects.filter(~Exists(posteriores))


def enviar_ejemplar(entrega, *, reintentar=True):
    estados = [Estado.PENDIENTE, Estado.ERROR] if reintentar else [Estado.PENDIENTE]
    if not _entregas_sin_rectificacion_posterior().filter(
        pk=entrega.pk, estado__in=estados,
    ).update(estado=Estado.ENVIANDO):
        return

    estado = Estado.ERROR
    enviada_en = None
    try:
        vigente = AutorizacionDocumentacionLaboral.objects.filter(trabajador_id=entrega.trabajador_id).first()
        if vigente is None or vigente.pk != entrega.consentimiento_id or not vigente.habilita_entrega_electronica:
            estado = Estado.PAPEL
        else:
            if enviar_pdf_archivado(entrega, vigente.correo_personal):
                estado = Estado.ENVIADO
                enviada_en = timezone.now()
    except Exception:
        logger.warning("No se pudo enviar el ejemplar laboral %s.", entrega.pk)

    EntregaDocumentacionLaboral.objects.filter(pk=entrega.pk).update(
        estado=estado, enviada_en=enviada_en,
    )


def enviar_pdf_archivado(entrega, correo):
    contenido = leer_pdf_laboral(entrega.ejemplar)
    if sha256(contenido).hexdigest() != entrega.sha256:
        raise ValueError("El ejemplar no coincide con la huella registrada.")
    mensaje = EmailMessage(
        subject="Tu ejemplar de documentación laboral",
        body="Adjuntamos tu ejemplar final. Conserva este correo para futuras consultas.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[correo],
    )
    mensaje.attach("documento-laboral.pdf", contenido, "application/pdf")
    return mensaje.send() == 1


def _procesar_envio_liquidacion(entrega_id):
    try:
        entrega = EntregaDocumentacionLaboral.objects.get(pk=entrega_id, origen__startswith="liquidacion:")
        enviar_ejemplar(entrega, reintentar=False)
    except Exception:
        logger.exception("No se pudo procesar el envío de la liquidación archivada %s.", entrega_id)
    finally:
        connections.close_all()


def programar_envio_liquidacion(entrega_id):
    envios_en_segundo_plano.submit(_procesar_envio_liquidacion, entrega_id)


def procesar_liquidaciones_pendientes(limite=10):
    pendientes = list(_entregas_sin_rectificacion_posterior().filter(
        origen__startswith="liquidacion:", estado=Estado.PENDIENTE,
    ).order_by("registrada_en", "pk")[:limite])
    for entrega in pendientes:
        enviar_ejemplar(entrega, reintentar=False)
    return len(pendientes)
