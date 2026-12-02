from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from planificacion.modelos import SitioSalidaPlanificacionDiaria
from planificacion.models import SitioBatchSemanal, SitioPlanificado

ESTADOS_HISTORICOS = ("excluido", "reemplazado")


def participaciones_semanales_reservadas():
    from planificacion.services.planificacion_diaria import ids_sitios_con_servicio_finalizado

    ultimo_inicio_vencido = timezone.localdate() - timedelta(days=7)
    return SitioBatchSemanal.objects.exclude(
        estado__in=ESTADOS_HISTORICOS,
    ).exclude(batch__estado="cancelado").exclude(
        Q(batch__fecha_inicio__lte=ultimo_inicio_vencido)
        & (
            Q(sitio_planificado__estado="completado")
            | Q(sitio_planificado_id__in=ids_sitios_con_servicio_finalizado())
        )
    )


@transaction.atomic
def liberar_sitios_de_semanas_vencidas(sitios_fisicos, *, hoy=None):
    """Devuelve al pool los pendientes al finalizar su semana asignada."""
    from planificacion.services.planificacion_diaria import (
        obtener_estado_operacional_servicio,
        obtener_servicios_operacionales_por_sitio,
    )

    hoy = hoy or timezone.localdate()
    ultimo_inicio_vencido = hoy - timedelta(days=7)
    vigentes = SitioBatchSemanal.objects.filter(
        sitio_planificado__sitio_id__in=sitios_fisicos,
    ).exclude(estado__in=ESTADOS_HISTORICOS)
    vencidos = list(
        vigentes.filter(
            batch__fecha_inicio__lte=ultimo_inicio_vencido,
            sitio_planificado__activo_en_mes=True,
        ).select_for_update(of=("self",)).order_by("pk").values_list("pk", "sitio_planificado_id")
    )
    if not vencidos:
        return

    ids = {sitio_id for _, sitio_id in vencidos}
    sitios = SitioPlanificado.objects.select_for_update().filter(pk__in=ids).order_by("pk")
    servicios = obtener_servicios_operacionales_por_sitio(ids)
    reservados = set(vigentes.filter(
        batch__fecha_inicio__gt=ultimo_inicio_vencido, sitio_planificado_id__in=ids,
    ).exclude(batch__estado="cancelado").values_list("sitio_planificado_id", flat=True))

    retirar = set()
    reiniciar = set()
    for sitio in sitios:
        servicio = obtener_estado_operacional_servicio(servicios.get(sitio.pk))
        if sitio.estado == "completado" or servicio["estado_planificacion"] in {
            "asignado", "en_ejecucion", "revision", "finalizado",
        }:
            continue
        retirar.add(sitio.pk)
        if sitio.pk not in reservados:
            reiniciar.add(sitio.pk)

    participaciones = [pk for pk, sitio_id in vencidos if sitio_id in retirar]
    ahora = timezone.now()
    motivo = "Liberado al terminar la semana asignada sin ejecución."
    SitioSalidaPlanificacionDiaria.objects.filter(sitio_batch_id__in=participaciones).exclude(
        estado__in=("retirado", "cancelado", "reprogramado", "finalizado", "revision", "en_ejecucion"),
    ).update(estado="retirado", motivo_reprogramacion=motivo, actualizado_en=ahora)
    SitioBatchSemanal.objects.filter(pk__in=participaciones).update(
        estado="reemplazado", motivo_exclusion=motivo, bloqueado_en_batch=False,
        es_reserva=False, actualizado_en=ahora,
    )
    SitioPlanificado.objects.filter(pk__in=reiniciar).update(
        fecha_planificada=None, orden_dia=0, estado_permiso="sin_gestion", estado="pendiente",
        bloqueado_motor=False, planificado_manualmente=False, motivo_bloqueo="", alerta_motor="",
        actualizado_en=ahora,
    )
