from django.db.models import Q
from django.utils import timezone

from .models import ContratoTrabajo

TIPOS_RENUNCIA = ("renuncia", "carta de renuncia")
DOCUMENTOS_DE_VIGENCIA = Q(tipo_documento_laboral__afecta_vigencia=True) | Q(tipo_documento_laboral__isnull=True)


def aplicar_renuncia(documento, hoy=None):
    hoy = hoy or timezone.localdate()
    if documento.fecha_inicio > hoy:
        return
    ContratoTrabajo.objects.filter(
        DOCUMENTOS_DE_VIGENCIA,
        tecnico_id=documento.tecnico_id,
        activo=True,
        fecha_inicio__lte=documento.fecha_inicio,
    ).exclude(pk=documento.pk).update(
        activo=False,
        notificar_vencimiento=False,
        cerrado_por=documento,
        motivo_cierre="Cerrado por renuncia",
    )


def aplicar_renuncias_efectivas(hoy):
    renuncias = Q()
    for nombre in TIPOS_RENUNCIA:
        renuncias |= Q(tipo_documento_laboral__nombre__iexact=nombre)
    documentos = ContratoTrabajo.objects.filter(
        renuncias, activo=True, tipo_documento_laboral__cierra_relacion_laboral=True,
        fecha_inicio__lte=hoy,
    ).order_by("-fecha_inicio", "-pk")
    for documento in documentos.iterator():
        aplicar_renuncia(documento, hoy)
