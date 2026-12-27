import re
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from openpyxl import Workbook

from facturacion.models import Proyecto
from usuarios.decoradores import rol_requerido
from usuarios.models import Notificacion

from .models import ActividadProyecto, MonthlyPayment, ProduccionCoordinacion, TarifaCoordinacion


ESTADOS_SERVICIO_APROBADO = ("aprobado_supervisor", "aprobado_pm", "aprobado_finanzas", "informe_subido", "finalizado")
Estado = ProduccionCoordinacion.Estado
CLASE_CAMPO = "mt-1 block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"


def coordinadores_activos():
    return get_user_model().objects.filter(is_active=True, roles__nombre="coordinador").order_by(
        "first_name", "last_name", "username",
    ).distinct()


def tarifa_vigente(servicio):
    return TarifaCoordinacion.objects.filter(
        actividad_id=servicio.actividad_id, actividad__proyecto_id=servicio.proyecto_id,
        vigente_desde__lte=timezone.localdate(),
    ).order_by("-vigente_desde").first()


def guardar_coordinacion(servicio, coordinador, mes):
    linea = ProduccionCoordinacion.objects.select_for_update(of=("self",)).filter(servicio=servicio).first()
    if linea and linea.estado != Estado.PENDIENTE:
        return
    if not coordinador:
        if linea:
            linea.delete()
        return
    if linea and linea.coordinador_id == coordinador.pk and linea.tarifa_id:
        return
    tarifa = tarifa_vigente(servicio)
    ProduccionCoordinacion.objects.update_or_create(servicio=servicio, defaults={
        "coordinador": coordinador, "mes": mes, "tarifa": tarifa,
        "valor": tarifa.valor if tarifa else None, "asignada_en": timezone.now(),
    })


class TarifaCoordinacionForm(forms.ModelForm):
    proyecto = forms.ModelChoiceField(
        queryset=Proyecto.objects.order_by("nombre"), empty_label="Seleccionar proyecto",
        widget=forms.Select(attrs={"class": CLASE_CAMPO}),
    )
    vigente_desde = forms.DateField(
        label="Mes de vigencia", input_formats=["%Y-%m"],
        widget=forms.DateInput(format="%Y-%m", attrs={
            "type": "month", "min": "2026-10", "class": CLASE_CAMPO,
        }),
    )

    class Meta:
        model = TarifaCoordinacion
        fields = ("proyecto", "actividad", "valor", "vigente_desde")
        widgets = {
            "actividad": forms.Select(attrs={"class": CLASE_CAMPO}),
            "valor": forms.NumberInput(attrs={"min": "0.01", "class": CLASE_CAMPO, "placeholder": "Ej. 35000"}),
        }
        labels = {"valor": "Valor por servicio (CLP)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        actividades = (
            ActividadProyecto.objects.filter(activa=True)
            .exclude(Q(nombre__iexact="Coordinación") | Q(nombre__iexact="Coordinacion"))
            .select_related("proyecto")
            .order_by("nombre")
        )
        self.fields["actividad"].queryset = actividades
        self.fields["actividad"].empty_label = "Seleccionar actividad"
        self.actividades_por_proyecto = dict(actividades.values_list("pk", "proyecto_id"))
        self.initial.setdefault("vigente_desde", timezone.localdate())

    def clean(self):
        datos = super().clean()
        proyecto, actividad = datos.get("proyecto"), datos.get("actividad")
        if proyecto and actividad and actividad.proyecto_id != proyecto.pk:
            self.add_error("actividad", "Selecciona una actividad del proyecto elegido.")
        return datos


class RevisionCoordinacionForm(forms.Form):
    decision = forms.ChoiceField(
        choices=[("aprobar", "Aprobar"), ("rechazar", "Rechazar")],
        widget=forms.Select(attrs={"class": CLASE_CAMPO}),
    )
    descuento = forms.DecimalField(
        required=False, min_value=0, max_digits=12, decimal_places=2, label="Descuento por servicio (CLP)",
        widget=forms.NumberInput(attrs={"class": CLASE_CAMPO, "step": "0.01", "min": "0"}),
    )
    motivo = forms.CharField(
        required=False, max_length=3000,
        widget=forms.Textarea(attrs={"rows": 2, "class": CLASE_CAMPO}),
    )

    def clean(self):
        datos = super().clean()
        if (datos.get("decision") == "rechazar" or datos.get("descuento")) and not datos.get("motivo"):
            self.add_error("motivo", "Indica el motivo del rechazo o descuento.")
        return datos


@login_required
@rol_requerido("admin", "pm")
@require_http_methods(["GET", "POST"])
def tarifas(request):
    form = TarifaCoordinacionForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Tarifa de coordinación creada.")
        return redirect(reverse("operaciones:administrar_tarifas") + "?vista=coordinacion")
    return render(request, "operaciones/administrar_tarifas.html", {
        "vista_coordinacion": True,
        "form": form,
        "tarifas": TarifaCoordinacion.objects.select_related("actividad__proyecto"),
    })


def _lineas():
    return ProduccionCoordinacion.objects.select_related(
        "servicio__proyecto", "servicio__actividad", "tarifa__actividad__proyecto", "coordinador", "pago",
    ).order_by("-mes", "servicio__du")


def _exportar_revision(lineas):
    libro = Workbook()
    hoja = libro.active
    hoja.title = "Coordinación"
    hoja.append(["DU", "ID Claro", "Proyecto", "Actividad", "Coordinador", "Mes",
                 "Tarifa (CLP)", "Descuento (CLP)", "Neto (CLP)", "Estado", "Motivo"])

    for linea in lineas:
        actividad = linea.tarifa.actividad if linea.tarifa_id else linea.servicio.actividad
        proyecto = actividad.proyecto if actividad else linea.servicio.proyecto
        if linea.pago and linea.pago.status == "paid":
            estado = "Pagada"
        elif not linea.tarifa_id:
            estado = "Pendiente de tarifa"
        elif linea.estado == Estado.PENDIENTE and linea.servicio.estado not in ESTADOS_SERVICIO_APROBADO:
            estado = "Esperando aprobación técnica"
        else:
            estado = linea.get_estado_display()

        hoja.append([
            linea.servicio.du, linea.servicio.id_claro, proyecto.nombre if proyecto else "",
            actividad.nombre if actividad else "",
            linea.coordinador.get_full_name().strip() or linea.coordinador.username,
            linea.mes, linea.valor, linea.descuento, linea.neto, estado, linea.motivo,
        ])
        for celda in hoja[hoja.max_row]:
            if isinstance(celda.value, str):
                celda.data_type = "s"
            elif 7 <= celda.column <= 9:
                celda.number_format = '"$"#,##0'

    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = hoja.dimensions
    for columna, ancho in zip("ABCDEFGHIJK", (14, 14, 25, 30, 28, 12, 17, 17, 17, 32, 48)):
        hoja.column_dimensions[columna].width = ancho

    respuesta = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    respuesta["Content-Disposition"] = 'attachment; filename="produccion_coordinacion.xlsx"'
    libro.save(respuesta)
    return respuesta


@login_required
@rol_requerido("admin", "pm")
@require_http_methods(["GET", "POST"])
def revision(request):
    lineas = _lineas()
    mes = request.GET.get("mes", "")
    du = request.GET.get("du", "").strip()
    if du:
        lineas = lineas.filter(servicio__du__icontains=re.sub(r"^du\s*", "", du, flags=re.IGNORECASE))
    id_claro = request.GET.get("id_claro", "").strip()
    if id_claro:
        lineas = lineas.filter(servicio__id_claro__icontains=id_claro)
    coordinador = request.GET.get("coordinador", "")
    if re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", mes):
        lineas = lineas.filter(mes=mes)
    else:
        mes = ""
    if coordinador.isdecimal() and len(coordinador) < 19:
        lineas = lineas.filter(coordinador_id=coordinador)
    if request.method == "GET" and request.GET.get("exportar") == "1":
        return _exportar_revision(lineas)
    exportar_qs = urlencode({
        "vista": "coordinacion", "du": du, "id_claro": id_claro,
        "mes": mes, "coordinador": coordinador, "exportar": 1,
    })
    form = RevisionCoordinacionForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        ids = {int(pk) for pk in request.POST.getlist("lineas") if pk.isdecimal() and len(pk) < 19}
        datos = form.cleaned_data
        with transaction.atomic():
            seleccion = list(
                ProduccionCoordinacion.objects.select_for_update(of=("self",))
                .filter(pk__in=lineas.filter(pk__in=ids).values("pk"))
                .select_related("servicio").order_by("pk")
            )
            if not seleccion or len(seleccion) != len(ids) or any(
                linea.estado != Estado.PENDIENTE
                or linea.valor is None or linea.servicio.estado not in ESTADOS_SERVICIO_APROBADO
                for linea in seleccion
            ):
                form.add_error(None, "Selecciona servicios pendientes de revisión, con aprobación técnica y tarifa.")
            else:
                rechazo = datos["decision"] == "rechazar"
                descuento = datos["descuento"] or 0
                if not rechazo and any(descuento >= linea.valor for linea in seleccion):
                    form.add_error("descuento", "El descuento debe ser inferior al valor de cada servicio seleccionado.")
                else:
                    for linea in seleccion:
                        linea.estado = Estado.RECHAZADA if rechazo else Estado.APROBADA
                        linea.descuento = linea.valor if rechazo else descuento
                        linea.motivo = datos["motivo"]
                        linea.revisada_por = request.user
                        linea.revisada_en = timezone.now()
                        linea.save(update_fields=["estado", "descuento", "motivo", "revisada_por", "revisada_en"])
                        Notificacion.objects.create(
                            usuario_id=linea.coordinador_id,
                            mensaje=f"Coordinación DU {linea.servicio.du}: {linea.get_estado_display()}."
                                    + (f" Motivo: {linea.motivo}" if linea.motivo else ""),
                            url=reverse("operaciones:produccion_tecnico") + "?vista=coordinacion",
                        )
                    messages.success(request, f"Se revisaron {len(seleccion)} servicios de coordinación.")
                    return redirect(request.get_full_path())
    return render(request, "operaciones/produccion_admin.html", {
        "vista_coordinacion": True,
        "lineas": lineas, "form": form, "revision": True, "mes": mes, "du": du, "id_claro": id_claro,
        "coordinador": coordinador, "coordinadores": coordinadores_activos(),
        "estados_aprobados": ESTADOS_SERVICIO_APROBADO, "exportar_qs": exportar_qs,
    })


@transaction.atomic
def preparar_pagos_coordinacion(coordinador):
    get_user_model().objects.select_for_update().get(pk=coordinador.pk)
    pendientes = ProduccionCoordinacion.objects.select_for_update(of=("self",)).filter(
        coordinador=coordinador, estado=Estado.APROBADA, pago__isnull=True,
        servicio__estado__in=ESTADOS_SERVICIO_APROBADO,
    ).order_by("mes", "pk")
    por_mes = {}
    for linea in pendientes:
        por_mes.setdefault(linea.mes, []).append(linea.pk)
    for mes, ids in por_mes.items():
        pago = MonthlyPayment.objects.select_for_update().filter(
            technician=coordinador, month=mes, concepto="coordinacion", status="pending_user",
        ).order_by("-pk").first()
        if pago is None:
            pago = MonthlyPayment.objects.create(
                technician=coordinador, month=mes, concepto="coordinacion", status="pending_user",
            )
        ProduccionCoordinacion.objects.filter(pk__in=ids).update(pago=pago)
        pago.amount = pago.lineas_coordinacion.aggregate(total=Sum("valor") - Sum("descuento"))["total"]
        pago.save(update_fields=["amount", "updated_at"])


@login_required
@require_http_methods(["GET"])
def mi_produccion(request):
    from .views_produccion import _contexto_produccion_movil, _json_produccion

    movil, autorizado = _contexto_produccion_movil(request)
    if movil and (not autorizado or not request.user.tiene_rol_coordinador):
        return _json_produccion({"message": "No tienes acceso a Mi producción de coordinación."}, 403)

    destino = reverse("operaciones:produccion_tecnico")
    if not request.user.tiene_rol_coordinador:
        return redirect(destino)
    if request.resolver_match and request.resolver_match.url_name == "mi_coordinacion":
        return redirect(destino + "?vista=coordinacion")

    lineas = _lineas().filter(coordinador=request.user)
    grupos = {}
    for linea in lineas:
        grupo = grupos.setdefault(linea.mes, {"mes": linea.mes, "lineas": [], "neto": 0})
        grupo["lineas"].append(linea)
        if linea.estado in (Estado.APROBADA, Estado.ACEPTADA):
            grupo["neto"] += linea.neto or 0

    if movil:
        resultado = []
        for grupo in grupos.values():
            filas = []
            for linea in grupo["lineas"]:
                actividad = linea.tarifa.actividad if linea.tarifa_id else linea.servicio.actividad
                proyecto = actividad.proyecto if actividad else linea.servicio.proyecto
                if linea.pago and linea.pago.status == "paid":
                    estado = "Pagada"
                elif not linea.tarifa_id:
                    estado = "Pendiente de tarifa"
                elif linea.estado == Estado.PENDIENTE and linea.servicio.estado not in ESTADOS_SERVICIO_APROBADO:
                    estado = "Esperando aprobación técnica"
                else:
                    estado = linea.get_estado_display()
                filas.append({
                    "id": linea.pk, "du": linea.servicio.du, "idClaro": linea.servicio.id_claro,
                    "proyecto": proyecto.nombre if proyecto else "",
                    "actividad": actividad.nombre if actividad else "", "mes": linea.mes,
                    "tarifa": linea.valor if linea.tarifa_id else None, "descuento": linea.descuento,
                    "neto": linea.neto if linea.tarifa_id else None,
                    "estado": estado, "codigoEstado": linea.estado, "motivo": linea.motivo,
                })
            resultado.append({"mes": grupo["mes"], "neto": grupo["neto"], "filas": filas})
        return _json_produccion({"api": "gz-mobile-coordination-v1", "grupos": resultado})

    return render(request, "operaciones/produccion_tecnico.html", {
        "vista_coordinacion": True,
        "meses_coordinacion": grupos.values(),
        "estados_aprobados": ESTADOS_SERVICIO_APROBADO,
    })
