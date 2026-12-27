import calendar
import io
import json
import logging
import os
import re
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO

import cloudinary.uploader
import openpyxl
# from rrhh.utils import agregar_firma_trabajador_a_ficha
import requests
from django.conf import settings
from .mobile import autorizacion_movil, contrato as contrato_movil, fecha as fecha_movil, responder

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q, Subquery, Sum
from django.http import (FileResponse, Http404, HttpResponse,
                         HttpResponseForbidden)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.encoding import smart_str
from django.utils.text import slugify
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from PIL import Image

from liquidaciones.firmas import decodificar_firma_png
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from rrhh.forms import (AprobacionAdelantoForm,
                        SolicitudAdelantoAdminForm)
from rrhh.models import (CronogramaPago, DiasVacacionesTomadosManualmente,
                         Feriado, FichaIngreso, SolicitudAdelanto,
                         SolicitudVacaciones)
from rrhh.utils import \
    generar_pdf_solicitud_vacaciones  # ⬅️ al inicio del archivo
from rrhh.utils import (generar_ficha_ingreso_pdf,
                        generar_pdf_solicitud_adelanto)
from .vigencia_laboral import DOCUMENTOS_DE_VIGENCIA, TIPOS_RENUNCIA, aplicar_renuncia
from usuarios.decoradores import rol_requerido
# from .utils import agregar_firma_pm_a_ficha
from usuarios.models import CustomUser  # Asegúrate de importar esto
from usuarios.utils import crear_notificacion

from .forms import (ContratoTrabajoForm,
                    DocumentoTrabajadorForm, FichaIngresoForm, FirmaForm,
                    ReemplazoDocumentoForm, RevisionVacacionesForm,
                    SolicitudAdelantoForm, SolicitudVacacionesForm,
                    TipoDocumentoForm, TipoDocumentoLaboralForm)
from .models import (AutorizacionDocumentacionLaboral, ContratoTrabajo, CronogramaPago, CustomUser,
                     DocumentoTrabajador, EntregaDocumentacionLaboral, RegistroHuellaLaboral,
                     TipoDocumento, TipoDocumentoLaboral)
from .utils import (calcular_estado_documento, contar_dias_habiles,
                    generar_pdf_solicitud_adelanto)
from .vigencia_laboral import DOCUMENTOS_DE_VIGENCIA, TIPOS_RENUNCIA, aplicar_renuncia

User = get_user_model()


logger = logging.getLogger(__name__)


def aplicar_impacto_documento_laboral(documento: ContratoTrabajo):
    """
    Aplica reglas seguras al crear/editar documentos laborales.

    Producción:
    - No cambia modelos.
    - No cambia rutas.
    - No toca Telegram.
    - Solo actualiza documentos anteriores del mismo trabajador.

    Reglas:
    - Si el documento cierra relación laboral, ejemplo Finiquito:
        * El nuevo documento queda activo.
        * Sin alerta.
        * Sin fecha término.
        * Apaga documentos anteriores del trabajador.
    - Si el documento afecta vigencia, ejemplo Contrato o Anexo:
        * El nuevo documento queda activo.
        * Alerta según configuración del tipo.
        * Apaga documentos anteriores activos del trabajador.
    """
    tipo = documento.tipo_documento_laboral

    if not tipo:
        return

    # ==============================
    # FINIQUITO / CIERRE LABORAL
    # ==============================
    if tipo.cierra_relacion_laboral:
        documento.activo = True
        documento.fecha_inicio = documento.fecha_inicio or timezone.localdate()
        documento.fecha_termino = None
        documento.notificar_vencimiento = False
        documento.save(
            update_fields=[
                "activo",
                "fecha_inicio",
                "fecha_termino",
                "notificar_vencimiento",
            ]
        )

        if tipo.nombre.strip().casefold() in TIPOS_RENUNCIA:
            aplicar_renuncia(documento)
            return

        ContratoTrabajo.objects.filter(
            tecnico=documento.tecnico,
            activo=True,
        ).exclude(pk=documento.pk).update(
            activo=False,
            notificar_vencimiento=False,
            cerrado_por=documento,
            motivo_cierre="Cerrado por finiquito",
        )

        return

    # ==============================
    # CONTRATO / ANEXO / ACUERDO
    # ==============================
    if tipo.afecta_vigencia:
        documento.activo = True
        documento.notificar_vencimiento = tipo.genera_alerta_vencimiento
        documento.save(
            update_fields=[
                "activo",
                "notificar_vencimiento",
            ]
        )

        ContratoTrabajo.objects.filter(
            DOCUMENTOS_DE_VIGENCIA,
            tecnico=documento.tecnico,
            activo=True,
        ).exclude(pk=documento.pk).update(
            activo=False,
            notificar_vencimiento=False,
            reemplazado_por=documento,
            motivo_cierre="Reemplazado por nuevo documento laboral",
        )


@staff_member_required
@rol_requerido('admin', 'pm', 'rrhh', 'supervisor')
def listar_contratos_admin(request):
    """
    Lista de documentos laborales para admin/PM/RRHH.

    Importante producción:
    - Sigue usando ContratoTrabajo.
    - No cambia rutas.
    - No toca Telegram.
    - No toca cron de alertas.
    - Solo cambia la forma de agrupar visualmente:
      una fila por trabajador y documentos desplegables.
    """
    qs = (
        ContratoTrabajo.objects
        .select_related('tecnico', 'tipo_documento_laboral')
        .order_by(
            'tecnico__first_name',
            'tecnico__last_name',
            'tecnico__identidad',
            '-fecha_inicio',
            '-id',
        )
    )

    identidad = request.GET.get('identidad', '').strip()
    nombre = request.GET.get('nombre', '').strip()
    status = request.GET.get('status', '').strip()

    # 🔹 filtros de fechas (rangos)
    fi_desde = request.GET.get('fi_desde', '').strip()
    fi_hasta = request.GET.get('fi_hasta', '').strip()
    ft_desde = request.GET.get('ft_desde', '').strip()
    ft_hasta = request.GET.get('ft_hasta', '').strip()

    if identidad:
        qs = qs.filter(tecnico__identidad__icontains=identidad)

    if nombre:
        qs = qs.filter(
            Q(tecnico__first_name__icontains=nombre) |
            Q(tecnico__last_name__icontains=nombre) |
            Q(tecnico__username__icontains=nombre)
        )

    # 🔹 aplicar rangos de fecha_inicio
    fi_desde_date = parse_date(fi_desde) if fi_desde else None
    fi_hasta_date = parse_date(fi_hasta) if fi_hasta else None

    if fi_desde_date:
        qs = qs.filter(fecha_inicio__gte=fi_desde_date)

    if fi_hasta_date:
        qs = qs.filter(fecha_inicio__lte=fi_hasta_date)

    # 🔹 aplicar rangos de fecha_termino
    ft_desde_date = parse_date(ft_desde) if ft_desde else None
    ft_hasta_date = parse_date(ft_hasta) if ft_hasta else None

    if ft_desde_date:
        qs = qs.filter(
            fecha_termino__isnull=False,
            fecha_termino__gte=ft_desde_date
        )

    if ft_hasta_date:
        qs = qs.filter(
            fecha_termino__isnull=False,
            fecha_termino__lte=ft_hasta_date
        )

    # Filtros por status usando fecha_termino
    hoy = timezone.localdate()

    if status == 'vigente':
        qs = qs.filter(
            Q(fecha_termino__isnull=True) |
            Q(fecha_termino__gt=hoy + timedelta(days=30))
        )
    elif status == 'por_vencer':
        qs = qs.filter(
            fecha_termino__isnull=False,
            fecha_termino__gte=hoy,
            fecha_termino__lte=hoy + timedelta(days=30),
        )
    elif status == 'vencido':
        qs = qs.filter(
            fecha_termino__isnull=False,
            fecha_termino__lt=hoy,
        )
    elif status == 'indefinido':
        qs = qs.filter(fecha_termino__isnull=True)

    # ==========================================================
    # ✅ AGRUPACIÓN VISUAL POR TRABAJADOR
    # No modifica datos. Solo prepara la información para template.
    # ==========================================================

    grupos_map = {}

    for contrato in qs:
        tecnico = contrato.tecnico
        tecnico_id = tecnico.id

        if tecnico_id not in grupos_map:
            grupos_map[tecnico_id] = {
                "trabajador": tecnico,
                "documento_principal": None,
                "documentos": [],
                "cantidad_documentos": 0,
            }

        grupos_map[tecnico_id]["documentos"].append(contrato)

    grupos = []

    for grupo in grupos_map.values():
        documentos = grupo["documentos"]

        # Orden interno del historial:
        # activos primero, luego fecha más reciente.
        documentos.sort(
            key=lambda c: (
                not getattr(c, 'activo', True),
                c.fecha_inicio or date.min,
                c.id or 0,
            ),
            reverse=True
        )

        # Documento principal visible:
        # 1) activo más reciente
        # 2) si no hay activo, el más reciente
        documento_principal = None

        for doc in documentos:
            tipo = doc.tipo_documento_laboral
            if tipo and not tipo.afecta_vigencia and (
                not tipo.cierra_relacion_laboral or doc.fecha_inicio > hoy
            ):
                continue
            if doc.activo:
                documento_principal = doc
                break

        if documento_principal is None and documentos:
            documento_principal = documentos[0]

        grupo["documento_principal"] = documento_principal
        grupo["cantidad_documentos"] = len(documentos)

        grupos.append(grupo)

    # Orden final de trabajadores por nombre
    grupos.sort(
        key=lambda g: (
            (g["trabajador"].first_name or "").lower(),
            (g["trabajador"].last_name or "").lower(),
            (g["trabajador"].identidad or ""),
        )
    )

    cantidad = request.GET.get('cantidad', '20')

    try:
        cantidad_int = int(cantidad)
    except ValueError:
        cantidad_int = 20

    paginator = Paginator(grupos, cantidad_int)
    page_number = request.GET.get('page') or 1
    pagina = paginator.get_page(page_number)

    filtros = {
        "identidad": identidad,
        "nombre": nombre,
        "status": status,
        "fi_desde": fi_desde,
        "fi_hasta": fi_hasta,
        "ft_desde": ft_desde,
        "ft_hasta": ft_hasta,
    }

    STATUS_CHOICES = [
        ("vigente", "Vigente"),
        ("por_vencer", "Por vencer"),
        ("vencido", "Vencido"),
        ("indefinido", "Indefinido"),
    ]

    return render(request, 'rrhh/listar_contratos_admin.html', {
        "pagina": pagina,
        "cantidad": str(cantidad_int),
        "filtros": filtros,
        "STATUS_CHOICES": STATUS_CHOICES,
        "autorizacion_documental_habilitada": settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA,
    })


@staff_member_required
@rol_requerido("admin", "pm", "rrhh")
def crear_tipo_documento_laboral(request):
    """
    Crea y edita tipos de documentos laborales usados por ContratoTrabajo.

    Importante:
    - No afecta contratos existentes.
    - No cambia rutas de archivos.
    - No toca Telegram ni alertas.
    """
    tipo_id = request.GET.get("editar")
    tipo_a_editar = None

    if tipo_id:
        tipo_a_editar = get_object_or_404(TipoDocumentoLaboral, pk=tipo_id)
        form = TipoDocumentoLaboralForm(request.POST or None, instance=tipo_a_editar)
    else:
        form = TipoDocumentoLaboralForm(request.POST or None)

    if request.method == "POST":
        if form.is_valid():
            tipo = form.save()

            if tipo_a_editar:
                messages.success(
                    request,
                    f"✅ Tipo de documento laboral '{tipo.nombre}' actualizado correctamente.",
                )
            else:
                messages.success(
                    request,
                    f"✅ Tipo de documento laboral '{tipo.nombre}' creado correctamente.",
                )

            return redirect("rrhh:crear_tipo_documento_laboral")

        messages.error(
            request,
            "❌ Error al guardar el tipo de documento laboral. Revisa los campos.",
        )

    tipos = TipoDocumentoLaboral.objects.all().order_by("nombre")

    return render(
        request,
        "rrhh/crear_tipo_documento_laboral.html",
        {
            "form": form,
            "tipos": tipos,
            "editando": tipo_a_editar,
        },
    )


@login_required
@autorizacion_movil
def listar_contratos_usuario(request):
    """
    Vista de documentos laborales para el propio usuario.

    Producción:
    - No cambia modelos.
    - No cambia rutas.
    - No toca admin.
    - No toca Telegram.
    - Muestra contrato, anexos, finiquitos e historial documental del usuario.
    """
    usuario = request.user

    documentos = list(
        ContratoTrabajo.objects.filter(tecnico=usuario)
        .select_related("tipo_documento_laboral")
        .order_by("-fecha_inicio", "-id")
    )

    # Orden interno:
    # activos primero, luego fecha más reciente.
    documentos.sort(
        key=lambda c: (
            not getattr(c, "activo", True),
            c.fecha_inicio or date.min,
            c.id or 0,
        ),
        reverse=True,
    )

    documento_principal = None

    for doc in documentos:
        if getattr(doc, "activo", True):
            documento_principal = doc
            break

    if documento_principal is None and documentos:
        documento_principal = documentos[0]

    if request.rrhh_movil:
        habilitada = settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA
        entregas = EntregaDocumentacionLaboral.objects.filter(trabajador=usuario) if habilitada else ()
        return responder({
            "documentos": [contrato_movil(doc) for doc in documentos],
            "principal": documento_principal.pk if documento_principal else None,
            "autorizacion": habilitada,
            "entregas": [{"id": entrega.pk, "titulo": entrega.titulo,
                          "fecha": fecha_movil(entrega.registrada_en, "%d/%m/%Y"),
                          "archivo": reverse("rrhh:descargar_ejemplar_laboral", args=[entrega.pk])}
                         for entrega in entregas],
        })

    return render(
        request,
        "rrhh/contratos_trabajo.html",
        {
            "documentos": documentos,
            "documento_principal": documento_principal,
            "cantidad_documentos": len(documentos),
            "autorizacion_documental_habilitada": settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA,
            "ejemplares_entregados": EntregaDocumentacionLaboral.objects.filter(trabajador=usuario)
            if settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA else (),
        },
    )


@staff_member_required
@rol_requerido("admin", "pm", "rrhh")
def crear_contrato(request):
    if request.method == "POST":
        indefinido = bool(request.POST.get("indefinido-check"))

        form = ContratoTrabajoForm(
            request.POST,
            request.FILES,
            indefinido=indefinido,
        )

        if form.is_valid():
            contrato = form.save(commit=False)

            tipo = contrato.tipo_documento_laboral

            # ==================================================
            # FINIQUITO / DOCUMENTO QUE CIERRA RELACIÓN LABORAL
            # ==================================================
            if tipo and tipo.cierra_relacion_laboral:
                contrato.fecha_inicio = contrato.fecha_inicio or timezone.localdate()
                contrato.fecha_termino = None
                contrato.notificar_vencimiento = False
                contrato.activo = True

            # ==================================================
            # CONTRATO / ANEXO / ACUERDO CON VIGENCIA
            # ==================================================
            else:
                if indefinido:
                    contrato.fecha_termino = None

                contrato.activo = True

                if tipo:
                    contrato.notificar_vencimiento = tipo.genera_alerta_vencimiento

            contrato.save()

            # ✅ Apaga documentos anteriores según el tipo creado
            aplicar_impacto_documento_laboral(contrato)

            crear_notificacion(
                usuario=contrato.tecnico,
                mensaje="Se ha generado un nuevo documento laboral. Puedes revisarlo en la plataforma.",
                url=reverse("rrhh:mis_contratos"),
                tipo="info",
            )

            messages.success(request, "✅ Documento laboral creado correctamente.")
            return redirect("rrhh:contratos_trabajo")

        messages.error(
            request,
            "❌ Error al crear el documento laboral. Revisa los campos marcados en rojo.",
        )

    else:
        form = ContratoTrabajoForm()

    return render(request, "rrhh/crear_contrato.html", {"form": form})


@staff_member_required
@rol_requerido("admin", "pm", "rrhh")
def toggle_notificacion_contrato(request, contrato_id):
    """
    Activa o desactiva las alertas de vencimiento para documentos laborales.

    Seguridad producción:
    - No permite activar alertas en finiquitos/documentos de cierre laboral.
    - No permite activar alertas en documentos inactivos.
    """
    contrato = get_object_or_404(
        ContratoTrabajo.objects.select_related("tecnico", "tipo_documento_laboral"),
        id=contrato_id,
    )

    if request.method != "POST":
        return redirect("rrhh:contratos_trabajo")

    tipo = contrato.tipo_documento_laboral

    # ✅ Finiquitos / cierres laborales nunca deben tener alerta
    if tipo and tipo.cierra_relacion_laboral:
        contrato.notificar_vencimiento = False
        contrato.save(update_fields=["notificar_vencimiento"])

        messages.warning(
            request,
            f"⚠️ Este documento corresponde a un cierre laboral y no puede generar alertas.",
        )
        return redirect(request.META.get("HTTP_REFERER", "rrhh:contratos_trabajo"))

    # ✅ Documentos inactivos tampoco deben generar alertas
    if not contrato.activo:
        contrato.notificar_vencimiento = False
        contrato.save(update_fields=["notificar_vencimiento"])

        messages.warning(
            request, f"⚠️ Este documento está inactivo y no puede generar alertas."
        )
        return redirect(request.META.get("HTTP_REFERER", "rrhh:contratos_trabajo"))

    notificar = "notificar" in request.POST and (not tipo or tipo.genera_alerta_vencimiento)
    contrato.notificar_vencimiento = notificar
    contrato.save(update_fields=["notificar_vencimiento"])

    if notificar:
        messages.success(
            request,
            f"🔔 Alertas de vencimiento activadas para {contrato.tecnico.get_full_name()}.",
        )
    else:
        messages.success(
            request,
            f"🔕 Alertas de vencimiento desactivadas para {contrato.tecnico.get_full_name()}.",
        )

    return redirect(request.META.get("HTTP_REFERER", "rrhh:contratos_trabajo"))


@staff_member_required
@rol_requerido("admin", "pm", "rrhh")
def editar_contrato(request, contrato_id):
    contrato = get_object_or_404(
        ContratoTrabajo.objects.select_related("tecnico", "tipo_documento_laboral"),
        id=contrato_id,
    )

    if request.method == "POST":
        indefinido = bool(request.POST.get("indefinido-check"))

        form = ContratoTrabajoForm(
            request.POST,
            request.FILES,
            instance=contrato,
            indefinido=indefinido,
        )

        if form.is_valid():
            contrato = form.save(commit=False)
            tipo = contrato.tipo_documento_laboral

            # ==================================================
            # FINIQUITO / DOCUMENTO QUE CIERRA RELACIÓN LABORAL
            # ==================================================
            if tipo and tipo.cierra_relacion_laboral:
                contrato.fecha_inicio = contrato.fecha_inicio or timezone.localdate()
                contrato.fecha_termino = None
                contrato.notificar_vencimiento = False
                contrato.activo = True

            # ==================================================
            # CONTRATO / ANEXO / ACUERDO CON VIGENCIA
            # ==================================================
            else:
                if indefinido:
                    contrato.fecha_termino = None

                contrato.activo = True

                if tipo:
                    contrato.notificar_vencimiento = tipo.genera_alerta_vencimiento

            # Reemplazo de archivo sólo si marcaron el checkbox
            reemplazar = form.cleaned_data.get("reemplazar_archivo")
            archivo_nuevo = request.FILES.get("archivo")

            if reemplazar and archivo_nuevo:
                if archivo_nuevo.content_type != "application/pdf":
                    messages.error(request, "❌ El archivo debe ser un PDF válido.")
                    return render(
                        request,
                        "rrhh/editar_contrato.html",
                        {"form": form, "contrato": contrato},
                    )

                try:
                    nombre_original = None

                    if contrato.archivo and contrato.archivo.name:
                        nombre_original = contrato.archivo.name.split("/")[-1]
                        contrato.archivo.delete(save=False)

                    if not nombre_original:
                        nombre_original = archivo_nuevo.name

                    archivo_nuevo.seek(0)
                    contenido = archivo_nuevo.read()

                    contrato.archivo.save(
                        nombre_original, ContentFile(contenido), save=False
                    )

                except Exception as e:
                    messages.error(request, f"❌ Error al subir el nuevo archivo: {e}")
                    return render(
                        request,
                        "rrhh/editar_contrato.html",
                        {"form": form, "contrato": contrato},
                    )

            contrato.save()

            # ✅ Aplica impacto también al editar:
            # - Finiquito apaga contratos/anexos anteriores.
            # - Contrato/anexo nuevo apaga documentos anteriores activos.
            aplicar_impacto_documento_laboral(contrato)

            messages.success(request, "✅ Documento laboral actualizado correctamente.")
            return redirect("rrhh:contratos_trabajo")

        messages.error(
            request,
            "❌ Error al actualizar el documento laboral. Revisa los campos marcados en rojo.",
        )

    else:
        form = ContratoTrabajoForm(
            instance=contrato,
            indefinido=(contrato.fecha_termino is None),
        )

    return render(
        request,
        "rrhh/editar_contrato.html",
        {"form": form, "contrato": contrato},
    )


@staff_member_required
@rol_requerido('admin', 'pm', 'rrhh')
def eliminar_contrato(request, contrato_id):
    contrato = get_object_or_404(ContratoTrabajo, id=contrato_id)

    if request.method == 'POST':
        try:
            if contrato.archivo and contrato.archivo.name:
                contrato.archivo.delete(save=False)
            contrato.delete()
            messages.success(request, "✅ Contrato eliminado correctamente.")
        except Exception as e:
            messages.error(
                request, f"❌ Ocurrió un error al eliminar el contrato: {e}")
        return redirect('rrhh:contratos_trabajo')

    return render(request, 'rrhh/eliminar_contrato.html', {'contrato': contrato})


@staff_member_required
def ver_contrato(request, contrato_id):
    from pathlib import Path

    from django.http import FileResponse

    try:
        contrato = get_object_or_404(ContratoTrabajo, id=contrato_id)

        try:
            archivo = contrato.archivo.open()
        except Exception as e:
            messages.error(request, f"❌ No se pudo acceder al archivo: {e}")
            return redirect('rrhh:contratos_trabajo')

        # 👉 Nombre de descarga "bonito"
        from usuarios.nombres_descarga import nombre_documento_descarga
        from django.utils.http import content_disposition_header
        base_name = nombre_documento_descarga(contrato.tipo_documento_laboral.nombre if contrato.tipo_documento_laboral_id else "Contrato de Trabajo", contrato.archivo.name, contrato.tecnico, extension_default=".pdf")
        # Si no tiene .pdf, se lo agregamos
        if not base_name.lower().endswith('.pdf'):
            base_name = f"{base_name}.pdf"

        # ✅ Mostramos el PDF (inline) pero con nombre .pdf al descargar
        response = FileResponse(archivo, content_type='application/pdf')
        # inline = se abre en el navegador, pero si el usuario guarda, usa ese nombre .pdf
        # si quieres que SIEMPRE se descargue, cambia "inline" por "attachment"
        response["Content-Disposition"] = content_disposition_header(False, base_name)
        return response

    except Exception as e:
        messages.error(request, f"❌ Error al mostrar el contrato: {e}")
        return redirect('rrhh:contratos_trabajo')




@staff_member_required
@rol_requerido("admin", "pm", "rrhh")
def descargar_contratos_unificados(request, trabajador_id):
    """
    Descarga todos los documentos laborales de un trabajador
    en un único PDF, sin modificar sus archivos originales.
    """
    from io import BytesIO

    from PyPDF2 import PdfMerger

    documentos = list(
        ContratoTrabajo.objects.filter(
            tecnico_id=trabajador_id,
        )
        .select_related("tecnico", "tipo_documento_laboral")
        .order_by("fecha_inicio", "pk")
    )

    # Orden documental:
    # 1. Contratos de trabajo.
    # 2. Anexos de contrato.
    # 3. Finiquitos.
    # 4. Otros documentos.
    # Dentro de cada grupo: del más antiguo al más reciente.
    prioridad_tipo = {
        1: 0,
        2: 1,
        3: 2,
    }

    documentos.sort(
        key=lambda documento: (
            prioridad_tipo.get(
                documento.tipo_documento_laboral_id,
                3,
            ),
            documento.fecha_inicio or date.min,
            documento.pk,
        )
    )

    if not documentos:
        raise Http404("No existen documentos laborales.")

    if any(not documento.archivo for documento in documentos):
        raise Http404(
            "El historial contiene documentos sin archivo."
        )

    merger = PdfMerger()
    archivos_abiertos = []

    try:
        for documento in documentos:
            try:
                archivo = documento.archivo.open("rb")
                archivos_abiertos.append(archivo)
                merger.append(archivo)

            except Exception:
                logger.exception(
                    "Error incorporando documento laboral %s",
                    documento.pk,
                )
                raise Http404(
                    "No fue posible unificar todos los documentos."
                )

        salida = BytesIO()
        merger.write(salida)
        contenido = salida.getvalue()

        if not contenido:
            raise Http404("El PDF unificado está vacío.")

        trabajador = documentos[0].tecnico

        # Nombre completo del trabajador para la descarga.
        nombres = (
            getattr(trabajador, "first_name", "") or ""
        ).strip()

        apellidos = (
            getattr(trabajador, "last_name", "") or ""
        ).strip()

        nombre_completo = " ".join(
            parte for parte in (nombres, apellidos) if parte
        )

        if not nombre_completo:
            nombre_completo = (
                getattr(trabajador, "get_full_name", lambda: "")()
                or ""
            ).strip()

        if not nombre_completo:
            nombre_completo = f"Trabajador {trabajador_id}"

        nombre_completo = re.sub(
            r'[\\/:*?"<>|\\r\\n]+',
            " ",
            nombre_completo,
        )

        nombre_completo = " ".join(nombre_completo.split())

        from usuarios.nombres_descarga import nombre_documento_descarga
        from django.utils.http import content_disposition_header
        nombre_archivo = nombre_documento_descarga("Documentos Laborales", "documentos.pdf", trabajador)

        respuesta = HttpResponse(
            contenido,
            content_type="application/pdf",
        )

        from django.utils.http import content_disposition_header

        respuesta["Content-Disposition"] = (
            content_disposition_header(
                as_attachment=True,
                filename=nombre_archivo,
            )
        )

        respuesta["Content-Length"] = str(len(contenido))

        return respuesta

    finally:
        merger.close()

        for archivo in archivos_abiertos:
            try:
                archivo.close()
            except Exception:
                pass



@login_required
@autorizacion_movil
def descargar_contrato(request, contrato_id):
    from pathlib import Path

    queryset = ContratoTrabajo.objects.all()

    # Los trabajadores solo acceden a sus propios documentos.
    # El personal administrativo mantiene el acceso existente.
    if request.rrhh_movil or not request.user.is_staff:
        queryset = queryset.filter(tecnico=request.user)

    contrato = get_object_or_404(queryset, id=contrato_id)

    if not contrato.archivo:
        raise Http404("Documento no disponible")

    try:
        archivo = contrato.archivo.open("rb")
    except Exception:
        logger.exception(
            "Error abriendo contrato %s para descarga",
            contrato_id,
        )
        raise Http404("Documento no disponible")

    from usuarios.nombres_descarga import nombre_documento_descarga
    from django.utils.http import content_disposition_header
    nombre = nombre_documento_descarga(contrato.tipo_documento_laboral.nombre if contrato.tipo_documento_laboral_id else "Contrato de Trabajo", contrato.archivo.name, contrato.tecnico, extension_default=".pdf")

    if not nombre.lower().endswith(".pdf"):
        nombre += ".pdf"

    return FileResponse(
        archivo,
        content_type="application/pdf",
        as_attachment=True,
        filename=nombre,
    )

@login_required
def listar_fichas_ingreso_usuario(request):
    fichas = FichaIngreso.objects.filter(usuario=request.user)
    return render(request, 'rrhh/listar_fichas_ingreso_usuario.html', {
        'fichas': fichas
    })

# Vista admin para listar fichas de ingreso (reutiliza ContratoTrabajo)


@staff_member_required
@rol_requerido('admin', 'pm', 'rrhh')
def listar_fichas_ingreso_admin(request):
    fichas = FichaIngreso.objects.all()
    return render(request, 'rrhh/listar_fichas_ingreso_admin.html', {'fichas': fichas})

# Crear ficha (reutilizando formulario)


@staff_member_required
@rol_requerido('admin', 'pm', 'rrhh')
def crear_ficha_ingreso(request):
    if request.method == 'POST':
        form = FichaIngresoForm(request.POST)
        if form.is_valid():
            ficha = form.save(commit=False)
            ficha.creado_por = request.user

            # Buscar usuario por RUT
            rut_limpio = ficha.rut.replace('.', '').replace('-', '')
            try:
                usuario = CustomUser.objects.get(
                    identidad__icontains=rut_limpio)
                ficha.usuario = usuario
            except CustomUser.DoesNotExist:
                ficha.usuario = None
                messages.warning(
                    request, "⚠️ No se encontró ningún usuario con el RUT ingresado. Se guardará sin asignación de usuario."
                )

            ficha.save()
            generar_ficha_ingreso_pdf(ficha)

            # Notificar al PM solo si hay usuario asignado
            if ficha.usuario:
                nombre_usuario = ficha.usuario.get_full_name()
            else:
                nombre_usuario = "un trabajador sin asignación"

            pms = CustomUser.objects.filter(roles__nombre='pm', is_active=True)
            for pm in pms:
                crear_notificacion(
                    usuario=pm,
                    mensaje=f"Debes revisar la nueva ficha de ingreso de {nombre_usuario}",
                    url=reverse('rrhh:listar_fichas_ingreso_admin'),
                    tipo='info'
                )

            messages.success(
                request, "Ficha de ingreso guardada exitosamente.")
            return redirect('rrhh:listar_fichas_ingreso_admin')
        else:
            messages.error(request, "Corrige los errores del formulario.")
    else:
        form = FichaIngresoForm()

    return render(request, 'rrhh/crear_ficha_ingreso.html', {'form': form})


@staff_member_required
@rol_requerido('admin', 'pm', 'rrhh')
def editar_ficha_ingreso(request, pk):
    ficha = get_object_or_404(FichaIngreso, pk=pk)
    estado_anterior = ficha.estado  # 👈 capturamos el estado antes de guardar

    if request.method == 'POST':
        form = FichaIngresoForm(request.POST, request.FILES, instance=ficha)
        if form.is_valid():
            ficha = form.save(commit=False)
            ficha_modificada = False

            # Si estaba firmada o rechazada, se reinicia
            if ficha.estado in ['rechazada_pm', 'rechazada_usuario', 'aprobada']:
                ficha.estado = 'pendiente_pm'
                ficha.firma_rrhh = None
                ficha.firma_pm = None
                ficha.firma_trabajador = None
                ficha_modificada = True

            ficha.save()
            generar_ficha_ingreso_pdf(ficha)

            # 🔔 Notificar al PM si corresponde
            if ficha.pm:
                print("🔔 Enviando notificación al PM...")
                crear_notificacion(
                    usuario=ficha.pm,
                    mensaje=f"La ficha de ingreso de {ficha.usuario.get_full_name()} ha sido modificada y requiere tu revisión.",
                    url=reverse('rrhh:listar_fichas_ingreso_admin'),
                    tipo='info'
                )

            messages.success(
                request, "Ficha actualizada correctamente y reiniciada para aprobación.")
            return redirect('rrhh:listar_fichas_ingreso_admin')
        else:
            print("❌ Formulario no válido:", form.errors)
    else:
        form = FichaIngresoForm(instance=ficha)

    return render(request, 'rrhh/editar_ficha_ingreso.html', {'form': form})


@login_required
@rol_requerido('admin', 'pm')
def rechazar_ficha_ingreso_pm(request, ficha_id):
    ficha = get_object_or_404(FichaIngreso, id=ficha_id)

    if request.method == 'POST':
        motivo = request.POST.get('motivo', '').strip()

        if not motivo:
            messages.error(
                request, "Debes ingresar un motivo para rechazar la ficha.")
            return redirect('rrhh:listar_fichas_ingreso_admin')

        ficha.estado = 'rechazada_pm'
        ficha.motivo_rechazo_pm = motivo
        ficha.save()

        # 🔔 Notificar a RRHH (quien creó la ficha)
        if ficha.creado_por:
            crear_notificacion(
                usuario=ficha.creado_por,
                mensaje=f"La ficha de ingreso para {ficha.usuario.get_full_name()} fue rechazada por el PM. Motivo: {motivo}",
                url=reverse('rrhh:listar_fichas_ingreso_admin'),
                tipo='warning'
            )

        messages.warning(
            request, "❌ Has rechazado la ficha correctamente. RRHH ha sido notificado.")
        return redirect('rrhh:listar_fichas_ingreso_admin')

    return redirect('rrhh:listar_fichas_ingreso_admin')


@login_required
@rol_requerido('admin', 'usuario')
def aprobar_ficha_ingreso_trabajador(request, ficha_id):
    ficha = get_object_or_404(FichaIngreso, id=ficha_id, usuario=request.user)

    if ficha.firma_trabajador:
        messages.info(request, "Ya has firmado esta ficha.")
        return redirect('dashboard:mis_fichas_ingreso')

    if not (ficha.firma_pm and ficha.firma_rrhh):
        messages.error(
            request, "No puedes firmar todavía. Aún falta la aprobación del PM o de RRHH.")
        return redirect('dashboard:mis_fichas_ingreso')

    ficha.firma_trabajador = request.user.firma_digital
    ficha.estado = 'completada'
    ficha.save()

    # ✅ Generar nuevo PDF con las tres firmas
    generar_ficha_ingreso_pdf(ficha)

    # 🔔 Notificar a RRHH
    rrhh_usuarios = CustomUser.objects.filter(roles__nombre='rrhh')
    for rrhh in rrhh_usuarios:
        crear_notificacion(
            usuario=rrhh,
            mensaje=f"El trabajador {request.user.get_full_name()} ha firmado su ficha de ingreso.",
            url=reverse('rrhh:listar_fichas_ingreso_admin', args=[ficha.id]),
            tipo='success'
        )

    # 🔔 Notificar al PM asignado
    if ficha.pm:
        crear_notificacion(
            usuario=ficha.pm,
            mensaje=f"{request.user.get_full_name()} ha firmado su ficha de ingreso.",
            url=reverse('rrhh:revisar_ficha_pm', args=[ficha.id]),
            tipo='info'
        )

    messages.success(request, "✅ Has aprobado y firmado tu ficha de ingreso.")
    return redirect('dashboard:mis_fichas_ingreso')


@login_required
@rol_requerido('usuario')
def rechazar_ficha_ingreso_trabajador(request, ficha_id):
    ficha = get_object_or_404(FichaIngreso, id=ficha_id, usuario=request.user)

    if request.method == 'POST':
        motivo = request.POST.get('motivo', '').strip()

        if not motivo:
            messages.error(
                request, "Debes ingresar un motivo para rechazar la ficha.")
            return redirect('rrhh:mis_fichas_ingreso')

        ficha.estado = 'rechazada_usuario'
        ficha.motivo_rechazo_usuario = motivo
        ficha.save()

        # 🔔 Notificar a RRHH
        rrhh_usuarios = CustomUser.objects.filter(
            is_active=True, is_staff=True)

        for rrhh in rrhh_usuarios:
            crear_notificacion(
                usuario=rrhh,
                mensaje=f"El trabajador {request.user.get_full_name()} ha rechazado su ficha de ingreso.",
                # ✅ Sin argumentos
                url=reverse('rrhh:listar_fichas_ingreso_admin'),
                tipo='warning'
            )

        messages.warning(
            request, "❌ Has rechazado la ficha correctamente. RRHH ha sido notificado.")
        return redirect('rrhh:mis_fichas_ingreso')

    return redirect('rrhh:mis_fichas_ingreso')


@rol_requerido('admin', 'pm')
def revisar_ficha_pm(request, ficha_id):
    ficha = get_object_or_404(FichaIngreso, id=ficha_id)

    if request.method == 'POST':
        accion = request.POST.get('accion')

        if accion == 'aprobar':
            ficha.estado = 'pendiente_usuario'  # ahora espera la aprobación del trabajador
            ficha.save()

            # 🔔 Notificar al trabajador
            if ficha.usuario:
                crear_notificacion(
                    usuario=ficha.usuario,
                    mensaje="Tu ficha de ingreso ha sido aprobada por el PM. Ahora debes revisarla y firmarla.",
                    url=reverse('rrhh:listar_fichas_ingreso_usuario'),
                    tipo='info'
                )

            messages.success(
                request, "Ficha aprobada y enviada al trabajador para su validación.")

        elif accion == 'rechazar':
            ficha.estado = 'rechazada_pm'
            ficha.save()

            # 🔔 Notificar a RRHH
            rrhh_usuarios = CustomUser.objects.filter(
                rol='rrhh')  # o usa es_rrhh=True
            for rrhh in rrhh_usuarios:
                crear_notificacion(
                    usuario=rrhh,
                    mensaje=f"La ficha de {ficha.usuario.get_full_name()} fue rechazada por el PM.",
                    # Ajusta si tienes detalle de ficha
                    url=reverse('rrhh:listar_fichas_ingreso_admin'),
                    tipo='warning'
                )

            messages.warning(
                request, "Ficha rechazada. Recursos Humanos ha sido notificado.")

        return redirect('rrhh:listar_fichas_ingreso_admin')

    return render(request, 'rrhh/revision_ficha_pm.html', {
        'ficha': ficha
    })


@login_required
@rol_requerido('pm', 'admin')
def firmar_ficha_pm(request, ficha_id):
    ficha = get_object_or_404(FichaIngreso, id=ficha_id)

    # No permitir firmar si ya está finalizada o rechazada
    if ficha.estado in ['rechazada_pm', 'rechazada_usuario', 'aprobada']:
        messages.error(
            request, "No se puede firmar una ficha ya finalizada o rechazada.")
        return redirect('rrhh:listar_fichas_ingreso_admin')

    # Validar que RRHH tenga firma digital
    if not ficha.creado_por or not ficha.creado_por.firma_digital:
        messages.error(
            request, "El responsable de RRHH aún no ha registrado su firma. No se puede continuar.")
        return redirect('rrhh:listar_fichas_ingreso_admin')

    # Validar que el PM actual tenga firma
    if not request.user.firma_digital:
        messages.error(
            request, "Debes tener una firma digital registrada para aprobar la ficha.")
        return redirect('rrhh:listar_fichas_ingreso_admin')

    # Verificar si ya fue firmada por el PM
    if ficha.firma_pm:
        messages.info(request, "Ya has firmado esta ficha.")
        return redirect('rrhh:listar_fichas_ingreso_admin')

    # Guardar firma, PM y actualizar estado
    ficha.firma_pm = request.user.firma_digital
    ficha.pm = request.user
    ficha.estado = 'pendiente_usuario'
    ficha.motivo_rechazo = None  # Limpiar rechazo anterior si lo hubo
    ficha.save()

    # 🔔 Notificar al trabajador que debe revisar y firmar
    if ficha.usuario:
        crear_notificacion(
            usuario=ficha.usuario,
            mensaje="Tu ficha de ingreso ha sido firmada por el PM. Revisa y firma para completar el proceso.",
            url=reverse('rrhh:mis_fichas_ingreso'),
            tipo='info'
        )

    messages.success(
        request, "✅ Ficha firmada correctamente. Ahora debe revisarla el trabajador.")
    return redirect('rrhh:listar_fichas_ingreso_admin')


@login_required
@rol_requerido('usuario', 'admin')
def firmar_ficha_ingreso(request, ficha_id):
    ficha = get_object_or_404(FichaIngreso, id=ficha_id, usuario=request.user)

    # Validar que el PM haya aprobado
    if not ficha.firma_pm:
        messages.error(
            request, "No puedes firmar esta ficha aún. Falta la aprobación del PM.")
        return redirect('rrhh:listar_fichas_ingreso_usuario')

    # Validar si falta alguna firma
    errores = []

    if not request.user.firma_digital or not hasattr(request.user.firma_digital, 'url'):
        errores.append(
            "Debes registrar tu firma digital antes de poder firmar la ficha.")
    if not ficha.pm or not ficha.pm.firma_digital:
        errores.append("El PM asignado aún no ha registrado su firma.")
    if not ficha.creado_por or not ficha.creado_por.firma_digital:
        errores.append("El encargado de RRHH aún no ha registrado su firma.")

    if errores:
        for e in errores:
            messages.error(request, e)

        fichas = FichaIngreso.objects.filter(
            usuario=request.user).order_by('-id')
        return render(request, 'rrhh/listar_fichas_ingreso_usuario.html', {'fichas': fichas})

    # Si es POST, firmamos
    if request.method == 'POST':
        ficha.firma_trabajador = request.user.firma_digital
        ficha.firma_rrhh = ficha.creado_por.firma_digital
        ficha.firma_pm = ficha.pm.firma_digital

        try:
            from rrhh.utils import firmar_ficha_ingreso_pdf
            firmar_ficha_ingreso_pdf(ficha)

            ficha.estado = 'aprobada'
            ficha.save()

            # 🔔 Notificar a RRHH que el trabajador firmó
            rrhh_usuarios = CustomUser.objects.filter(roles__nombre='rrhh')
            for rrhh in rrhh_usuarios:
                crear_notificacion(
                    usuario=rrhh,
                    mensaje=f"La ficha de ingreso de {request.user.get_full_name()} ha sido firmada por el trabajador.",
                    url=reverse('rrhh:listar_fichas_ingreso_admin'),
                    tipo='info'
                )

            messages.success(request, "✅ Ficha firmada correctamente.")
        except Exception as e:
            messages.error(
                request, f"No se pudo completar la firma del PDF: {e}")

        return redirect('rrhh:listar_fichas_ingreso_usuario')

    return redirect('rrhh:listar_fichas_ingreso_usuario')


@login_required
@rol_requerido('usuario', 'admin')
def rechazar_ficha_ingreso(request, ficha_id):
    ficha = get_object_or_404(FichaIngreso, id=ficha_id, usuario=request.user)

    if ficha.firma_pm and not ficha.firma_trabajador:
        ficha.estado = 'rechazada_usuario'
        ficha.save()

        # 🔔 Notificar a RRHH
        rrhh_usuarios = CustomUser.objects.filter(roles__nombre='rrhh')
        for rrhh in rrhh_usuarios:
            crear_notificacion(
                usuario=rrhh,
                mensaje=f"La ficha de ingreso de {request.user.get_full_name()} fue rechazada por el trabajador.",
                url=reverse('rrhh:listar_fichas_ingreso_admin'),
                tipo='warning'
            )

        messages.warning(
            request, "❌ Has rechazado la ficha. RRHH ha sido notificado.")
    else:
        messages.error(
            request, "⚠️ No puedes rechazar esta ficha en su estado actual.")

    return redirect('rrhh:listar_fichas_ingreso_usuario')


@staff_member_required
@rol_requerido('admin', 'pm', 'rrhh')
def eliminar_ficha_ingreso(request, pk):
    ficha = get_object_or_404(FichaIngreso, pk=pk)

    if request.method == 'POST':
        try:
            if ficha.archivo and ficha.archivo.name:
                # ✅ Elimina el PDF de Cloudinary
                ficha.archivo.delete(save=False)

            ficha.delete()
            messages.success(request, "Ficha eliminada correctamente.")
        except Exception as e:
            messages.error(
                request, f"Ocurrió un error al eliminar la ficha: {e}")

        return redirect('rrhh:listar_fichas_ingreso_admin')

    return render(request, 'rrhh/eliminar_ficha_ingreso.html', {'ficha': ficha})


@login_required
@rol_requerido('admin', 'pm', 'rrhh')
def generar_ficha_pdf(request, ficha_id):
    ficha = get_object_or_404(FichaIngreso, id=ficha_id)

    # Generar PDF temporal
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter)
    styles = getSampleStyleSheet()
    elements = [
        Paragraph("FICHA DE INGRESO DE PERSONAL", styles['Heading1']),
        Spacer(1, 12),
        Paragraph(
            f"Nombre: {ficha.nombres} {ficha.apellidos}", styles['Normal']),
        Paragraph(f"RUT: {ficha.rut}", styles['Normal']),
        Paragraph(f"Cargo: {ficha.cargo}", styles['Normal']),
        Paragraph(f"Proyecto: {ficha.faena}", styles['Normal']),
        # ... más campos según corresponda ...
    ]
    doc.build(elements)
    buffer.seek(0)

    # Nombre de archivo lógico para descarga
    nombre_archivo = f"FichaIngreso_{ficha.rut.replace('.', '').replace('-', '')}.pdf"
    return FileResponse(buffer, as_attachment=True, filename=nombre_archivo)


def exportar_fichas_ingreso_excel(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Fichas de Ingreso"

    # Encabezados organizados por sección del formulario
    encabezados = [
        'Usuario', 'Nombres', 'Apellidos', 'RUT', 'Fecha de nacimiento', 'Edad',
        'Sexo', 'Estado civil', 'Nacionalidad', 'Hijos', 'Nivel estudios',
        'Profesión u oficio',
        'Dirección', 'Comuna', 'Región',
        'Teléfono', 'Correo electrónico',
        'Nombre contacto emergencia', 'Teléfono emergencia', 'Parentesco emergencia',
        'Dirección emergencia',
        'AFP', 'Salud',
        'Banco 1', 'Tipo cuenta 1', 'Número cuenta 1',
        'Banco 2', 'Tipo cuenta 2', 'Número cuenta 2',
        'Cargo', 'Jefe directo', 'Proyecto', 'Fecha inicio',
        'Tipo contrato', 'Jornada', 'Sueldo base', 'Bono', 'Colación', 'Movilización',
        'Talla polera', 'Talla pantalón', 'Talla zapato', 'Observaciones',
        'Estado ficha', 'Motivo rechazo PM', 'Motivo rechazo usuario',
    ]
    ws.append(encabezados)

    # Obtener fichas
    fichas = FichaIngreso.objects.select_related('usuario').all()

    # Agregar datos
    for ficha in fichas:
        ws.append([
            ficha.usuario.get_full_name() if ficha.usuario else '',
            ficha.nombres,
            ficha.apellidos,
            ficha.rut,
            ficha.fecha_nacimiento.strftime(
                '%d-%m-%Y') if ficha.fecha_nacimiento else '',
            ficha.edad,
            ficha.sexo,
            ficha.estado_civil,
            ficha.nacionalidad,
            ficha.hijos,
            ficha.nivel_estudios,
            ficha.profesion_u_oficio,
            ficha.direccion,
            ficha.comuna,
            ficha.region,
            ficha.telefono,
            ficha.email,
            ficha.nombre_contacto_emergencia,
            ficha.telefono_emergencia,
            ficha.parentesco_emergencia,
            ficha.direccion_emergencia,
            ficha.afp,
            ficha.salud,
            ficha.banco,
            ficha.tipo_cuenta,
            ficha.numero_cuenta,
            ficha.banco_2,
            ficha.tipo_cuenta_2,
            ficha.numero_cuenta_2,
            ficha.cargo,
            ficha.jefe_directo,
            ficha.proyecto,
            ficha.fecha_inicio.strftime(
                '%d-%m-%Y') if ficha.fecha_inicio else '',
            ficha.tipo_contrato,
            ficha.jornada,
            ficha.sueldo_base,
            ficha.bono,
            ficha.colacion,
            ficha.movilizacion,
            ficha.talla_polera,
            ficha.talla_pantalon,
            ficha.talla_zapato,
            ficha.observaciones,
            ficha.get_estado_display(),
            ficha.motivo_rechazo_pm or '',
            ficha.motivo_rechazo_usuario or '',
        ])

    # Crear hoja de resumen
    ws_resumen = wb.create_sheet(title="Resumen")

    resumenes = {
        "Sexo": Counter(ficha.sexo or "No definido" for ficha in fichas),
        "Nacionalidad": Counter(ficha.nacionalidad or "No definida" for ficha in fichas),
        "AFP": Counter(ficha.afp or "No definida" for ficha in fichas),
        "Salud": Counter(ficha.salud or "No definida" for ficha in fichas),
        "Tipo de Contrato": Counter(ficha.tipo_contrato or "No definido" for ficha in fichas),
        "Talla Polera": Counter(ficha.talla_polera or "No definida" for ficha in fichas),
        "Talla Pantalón": Counter(ficha.talla_pantalon or "No definida" for ficha in fichas),
        "Talla Zapato": Counter(ficha.talla_zapato or "No definida" for ficha in fichas),
    }

    fila = 1
    for titulo, conteo in resumenes.items():
        ws_resumen.cell(row=fila, column=1,
                        value=titulo).font = Font(bold=True)
        fila += 1
        ws_resumen.cell(row=fila, column=1,
                        value="Valor").font = Font(bold=True)
        ws_resumen.cell(row=fila, column=2,
                        value="Cantidad").font = Font(bold=True)
        fila += 1
        for valor, cantidad in conteo.items():
            ws_resumen.cell(row=fila, column=1, value=valor)
            ws_resumen.cell(row=fila, column=2, value=cantidad)
            fila += 1
        fila += 2

    # Generar respuesta
    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = 'attachment; filename=FichasIngreso.xlsx'
    wb.save(response)
    return response


@login_required
@rol_requerido('usuario')
def mis_vacaciones(request):
    usuario = request.user

    # Llamar al método del modelo para obtener días disponibles
    dias_disponibles = usuario.obtener_dias_vacaciones_disponibles()

    # Obtener los días cargados manualmente si existen
    try:
        dias_manuales = usuario.vacaciones_manuales.cantidad_dias
    except DiasVacacionesTomadosManualmente.DoesNotExist:
        dias_manuales = 0

    if request.method == 'POST':
        form = SolicitudVacacionesForm(request.POST, usuario=usuario)
        if form.is_valid():
            solicitud = form.save(commit=False)
            solicitud.usuario = usuario
            solicitud.dias_solicitados = form.cleaned_data.get(
                'dias_solicitados', 0)
            solicitud.save()

            # Notificar a todos los supervisores si no hay uno asignado
            if usuario.supervisor:
                crear_notificacion(
                    usuario=usuario.supervisor,
                    mensaje=f"{usuario.get_full_name()} ha solicitado vacaciones.",
                    url=reverse('rrhh:revisar_supervisor'),
                    tipo='info'
                )
            else:
                supervisores = CustomUser.objects.filter(
                    roles__nombre='supervisor').distinct()
                for supervisor in supervisores:
                    crear_notificacion(
                        usuario=supervisor,
                        mensaje=f"{usuario.get_full_name()} ha solicitado vacaciones.",
                        url=reverse('rrhh:revisar_supervisor'),
                        tipo='info'
                    )

            messages.success(request, "Solicitud enviada correctamente.")
            return redirect('rrhh:mis_vacaciones')

    else:
        form = SolicitudVacacionesForm(usuario=usuario)

    solicitudes = SolicitudVacaciones.objects.filter(
        usuario=usuario).order_by('-fecha_solicitud')

    feriados = Feriado.objects.values_list('fecha', flat=True)
    feriados_json = json.dumps([f.strftime("%Y-%m-%d") for f in feriados])

    context = {
        'dias_disponibles': dias_disponibles,
        'form': form,
        'solicitudes': solicitudes,
        'feriados_json': feriados_json,
        'dias_manuales': dias_manuales
    }

    return render(request, 'rrhh/solicitud_vacaciones.html', context)


@login_required
def editar_solicitud_vacaciones(request, pk):
    solicitud = get_object_or_404(
        SolicitudVacaciones, pk=pk, usuario=request.user)

    if solicitud.estatus != 'pendiente_supervisor':
        mensajes_estado = {
            'rechazada_supervisor': "No puedes editar una solicitud que fue rechazada por el supervisor.",
            'pendiente_pm': "No puedes editar una solicitud que ya fue enviada al PM.",
            'rechazada_pm': "No puedes editar una solicitud que fue rechazada por el PM.",
            'pendiente_rrhh': "No puedes editar una solicitud que ya fue enviada a RRHH.",
            'rechazada_rrhh': "No puedes editar una solicitud que fue rechazada por RRHH.",
            'rechazada_admin': "No puedes editar una solicitud que fue rechazada por administración.",
            'aprobada': "No puedes editar una solicitud que ya fue aprobada.",
        }
        mensaje = mensajes_estado.get(
            solicitud.estatus, "No puedes editar esta solicitud.")
        messages.warning(request, mensaje)
        return redirect('rrhh:mis_vacaciones')

    if request.method == 'POST':
        form = SolicitudVacacionesForm(request.POST, instance=solicitud)
        if form.is_valid():
            solicitud = form.save(commit=False)

            # Recalcular los días hábiles
            fecha_inicio = form.cleaned_data['fecha_inicio']
            fecha_fin = form.cleaned_data['fecha_fin']
            dias = contar_dias_habiles(fecha_inicio, fecha_fin)

            solicitud.dias_solicitados = dias
            solicitud.save()
            messages.success(request, "Solicitud actualizada correctamente.")
            return redirect('rrhh:mis_vacaciones')
    else:
        form = SolicitudVacacionesForm(instance=solicitud)

    return render(request, 'rrhh/editar_solicitud_vacaciones.html', {
        'form': form,
        'solicitud': solicitud
    })


@login_required
def eliminar_solicitud_vacaciones(request, pk):
    solicitud = get_object_or_404(
        SolicitudVacaciones, pk=pk, usuario=request.user)

    if solicitud.estatus != 'pendiente_supervisor':
        mensajes_estado = {
            'rechazada_supervisor': "No puedes eliminar una solicitud rechazada por el supervisor.",
            'pendiente_pm': "No puedes eliminar una solicitud que ya fue enviada al PM.",
            'rechazada_pm': "No puedes eliminar una solicitud rechazada por el PM.",
            'pendiente_rrhh': "No puedes eliminar una solicitud que ya fue enviada a RRHH.",
            'rechazada_rrhh': "No puedes eliminar una solicitud rechazada por RRHH.",
            'rechazada_admin': "No puedes eliminar una solicitud rechazada por administración.",
            'aprobada': "No puedes eliminar una solicitud que ya fue aprobada.",
        }
        mensaje = mensajes_estado.get(
            solicitud.estatus, "No puedes eliminar esta solicitud.")
        messages.warning(request, mensaje)
        return redirect('rrhh:mis_vacaciones')

    if request.method == 'POST':
        solicitud.delete()
        messages.success(request, "Solicitud eliminada correctamente.")
        return redirect('rrhh:mis_vacaciones')

    return render(request, 'rrhh/confirmar_eliminacion.html', {
        'solicitud': solicitud
    })

# --- Vista para Supervisor ---


@staff_member_required
@rol_requerido('supervisor', 'admin')
def revisar_solicitudes_supervisor(request):
    if not request.user.es_supervisor and not request.user.es_admin_general:
        return HttpResponseForbidden("No tienes permiso para ver esta vista.")

    solicitudes = SolicitudVacaciones.objects.filter(
        estatus='pendiente_supervisor').order_by('fecha_solicitud')

    return render(request, 'rrhh/revisar_vacaciones_supervisor.html', {
        'solicitudes': solicitudes,
        'titulo': "Solicitudes Pendientes - Supervisor",
        'rol': 'supervisor',
    })

# --- Vista para PM ---


@staff_member_required
@rol_requerido('pm', 'admin')
def revisar_solicitudes_pm(request):
    if not request.user.es_pm and not request.user.es_admin_general:
        return HttpResponseForbidden("No tienes permiso para ver esta vista.")

    solicitudes = SolicitudVacaciones.objects.filter(
        estatus='pendiente_pm').order_by('fecha_solicitud')

    return render(request, 'rrhh/revisar_vacaciones_pm.html', {
        'solicitudes': solicitudes,
        'titulo': "Solicitudes Pendientes - PM",
        'rol': 'pm',
    })

# --- Vista para RRHH ---


@staff_member_required
@rol_requerido('rrhh', 'admin')
def revisar_solicitudes_rrhh(request):
    if not request.user.es_rrhh and not request.user.es_admin_general:
        return HttpResponseForbidden("No tienes permiso para ver esta vista.")

    # Recoger filtros desde GET
    identidad = request.GET.get('identidad', '').strip()
    nombre = request.GET.get('nombre', '').strip()
    estatus = request.GET.get('estatus', '').strip()

    # Filtros base
    solicitudes = SolicitudVacaciones.objects.all()

    if identidad:
        solicitudes = solicitudes.filter(
            usuario__identidad__icontains=identidad)

    if nombre:
        solicitudes = solicitudes.filter(
            Q(usuario__first_name__icontains=nombre) |
            Q(usuario__last_name__icontains=nombre)
        )

    if estatus:
        solicitudes = solicitudes.filter(estatus=estatus)

    solicitudes = solicitudes.order_by('-fecha_solicitud')

    return render(request, 'rrhh/revisar_vacaciones_rrhh.html', {
        'solicitudes': solicitudes,
        'filtros': {
            'identidad': identidad,
            'nombre': nombre,
            'estatus': estatus,
        }
    })


@staff_member_required
@rol_requerido('supervisor', 'pm', 'rrhh', 'admin')
def revisar_solicitud(request, solicitud_id):
    solicitud = get_object_or_404(SolicitudVacaciones, pk=solicitud_id)

    # Detectar rol activo
    if request.user.es_supervisor:
        rol = 'supervisor'
    elif request.user.es_pm:
        rol = 'pm'
    elif request.user.es_rrhh or request.user.es_admin_general:
        rol = 'rrhh'
    else:
        return HttpResponseForbidden("No tienes permiso para revisar esta solicitud.")

    transiciones_validas = {
        'supervisor': 'pendiente_supervisor',
        'pm': 'pendiente_pm',
        'rrhh': 'pendiente_rrhh',
    }

    if transiciones_validas.get(rol) != solicitud.estatus:
        return HttpResponseForbidden("No puedes revisar esta solicitud.")

    if request.method == 'POST':
        form = RevisionVacacionesForm(request.POST)
        if form.is_valid():
            accion = request.POST.get('accion')
            observacion = form.cleaned_data['observacion']
            solicitud.observacion = observacion

            if accion == 'aprobar':
                if rol == 'supervisor':
                    solicitud.estatus = 'pendiente_pm'
                elif rol == 'pm':
                    solicitud.estatus = 'pendiente_rrhh'
                elif rol == 'rrhh':
                    solicitud.estatus = 'aprobada'
            elif accion == 'rechazar':
                solicitud.estatus = f'rechazada_{rol}'

            solicitud.save()
            messages.success(
                request, f"Solicitud {'aprobada' if accion == 'aprobar' else 'rechazada'} exitosamente.")
            return redirect('rrhh:revisar_' + rol)
    else:
        form = RevisionVacacionesForm()

    return render(request, 'rrhh/revisar_solicitud_vacaciones.html', {
        'solicitud': solicitud,
        'form': form
    })


@staff_member_required
# ✅ Solo admin general y RRHH pueden acceder
@rol_requerido('admin', 'rrhh')
def revisar_todas_vacaciones(request):
    if not request.user.es_admin_general and not request.user.es_rrhh:
        return HttpResponseForbidden("No tienes permiso para ver esta vista.")

    solicitudes = SolicitudVacaciones.objects.all().order_by('-fecha_solicitud')

    return render(request, 'rrhh/revisar_todas_vacaciones.html', {
        'solicitudes': solicitudes,
        'titulo': "Todas las Solicitudes de Vacaciones",
        'rol': 'rrhh' if request.user.es_rrhh else 'admin',
    })


@staff_member_required
@rol_requerido('supervisor', 'pm', 'rrhh', 'admin')
def rechazar_solicitud_vacaciones(request):
    if request.method == 'POST':
        solicitud_id = request.POST.get('solicitud_id')
        observacion = request.POST.get('observacion')
        solicitud = get_object_or_404(SolicitudVacaciones, pk=solicitud_id)

        # Detectar el rol de mayor privilegio permitido
        if request.user.es_supervisor:
            rol_usuario = 'supervisor'
        elif request.user.es_pm:
            rol_usuario = 'pm'
        elif request.user.es_rrhh:
            rol_usuario = 'rrhh'
        elif request.user.es_admin_general:
            rol_usuario = 'admin'
        else:
            return HttpResponseForbidden("Rol no válido para esta acción.")

        # Definir estatus de rechazo
        estatus_rechazo = {
            'supervisor': 'rechazada_supervisor',
            'pm': 'rechazada_pm',
            'rrhh': 'rechazada_rrhh',
            'admin': 'rechazada_admin'
        }[rol_usuario]

        solicitud.estatus = estatus_rechazo
        solicitud.observacion = observacion

        # Registrar quién rechazó
        if rol_usuario == 'supervisor':
            solicitud.aprobado_por_supervisor = request.user
        elif rol_usuario == 'pm':
            solicitud.aprobado_por_pm = request.user
        elif rol_usuario == 'rrhh':
            solicitud.aprobado_por_rrhh = request.user

        solicitud.save()

        # 🔔 Notificar al trabajador del rechazo
        crear_notificacion(
            usuario=solicitud.usuario,
            mensaje=f"❌ Tu solicitud de vacaciones fue rechazada por {rol_usuario.upper()}. Motivo: {observacion}",
            url=reverse('rrhh:mis_vacaciones'),
            tipo='error'
        )

        messages.success(
            request, f"Solicitud rechazada por {rol_usuario.upper()}.")

        redirecciones = {
            'supervisor': 'rrhh:revisar_supervisor',
            'pm': 'rrhh:revisar_pm',
            'rrhh': 'rrhh:revisar_rrhh',
            'admin': 'rrhh:revisar_todas_vacaciones'
        }

        return redirect(reverse(redirecciones[rol_usuario]))

    return HttpResponseForbidden("Acceso denegado.")


@rol_requerido('supervisor', 'admin')
def aprobar_vacacion_supervisor(request, pk):
    solicitud = get_object_or_404(SolicitudVacaciones, pk=pk)

    if solicitud.estatus == 'pendiente_supervisor':
        solicitud.estatus = 'pendiente_pm'
        solicitud.aprobado_por_supervisor = request.user
        solicitud.save()

        # 🔔 Notificar al PM (si hay uno asignado, o a todos los PM)
        mensaje_pm = f"{solicitud.usuario.get_full_name()} realizó una solicitud de vacaciones la cual está pendiente por ti."
        url_pm = reverse('rrhh:revisar_pm')

        if solicitud.usuario.pm:
            crear_notificacion(
                usuario=solicitud.usuario.pm,
                mensaje=mensaje_pm,
                url=url_pm,
                tipo='info'
            )
        else:
            pms = CustomUser.objects.filter(roles__nombre='pm').distinct()
            for pm in pms:
                crear_notificacion(
                    usuario=pm,
                    mensaje=mensaje_pm,
                    url=url_pm,
                    tipo='info'
                )

        # 🔔 Notificar al trabajador que avanzó al siguiente paso
        crear_notificacion(
            usuario=solicitud.usuario,
            mensaje="Tu solicitud de vacaciones fue aprobada por el Supervisor y está pendiente por aprobación del PM.",
            url=reverse('rrhh:mis_vacaciones'),
            tipo='success'
        )

        messages.success(request, "Solicitud aprobada y enviada al PM.")
    else:
        messages.warning(
            request, "La solicitud no está pendiente para Supervisor.")

    return redirect('rrhh:revisar_supervisor')


@rol_requerido('pm', 'admin')
def aprobar_vacacion_pm(request, pk):
    solicitud = get_object_or_404(SolicitudVacaciones, pk=pk)

    if solicitud.estatus == 'pendiente_pm':
        solicitud.estatus = 'pendiente_rrhh'
        solicitud.aprobado_por_pm = request.user
        solicitud.save()

        # 🔔 Notificar a todos los usuarios con rol 'rrhh'
        mensaje_rrhh = f"{solicitud.usuario.get_full_name()} realizó una solicitud de vacaciones la cual está pendiente por ti."
        url_rrhh = reverse('rrhh:revisar_rrhh')

        rrhhs = CustomUser.objects.filter(roles__nombre='rrhh').distinct()
        for rrhh in rrhhs:
            crear_notificacion(
                usuario=rrhh,
                mensaje=mensaje_rrhh,
                url=url_rrhh,
                tipo='info'
            )

        # 🔔 Notificar al trabajador
        crear_notificacion(
            usuario=solicitud.usuario,
            mensaje="Tu solicitud de vacaciones fue aprobada por el PM y está pendiente por RRHH.",
            url=reverse('rrhh:mis_vacaciones'),
            tipo='success'
        )

        messages.success(request, "Solicitud aprobada y enviada a RRHH.")
    else:
        messages.warning(request, "La solicitud no está pendiente para PM.")

    return redirect('rrhh:revisar_pm')


@staff_member_required
@rol_requerido('admin', 'rrhh')
def aprobar_vacacion_rrhh(request, pk):
    solicitud = get_object_or_404(SolicitudVacaciones, pk=pk)

    if solicitud.estatus != 'pendiente_rrhh':
        messages.error(request, "Esta solicitud ya fue revisada.")
        return redirect('rrhh:revisar_rrhh')

    trabajador = solicitud.usuario
    pm = solicitud.aprobado_por_pm
    rrhh = request.user

    # Validación de firmas
    faltantes = []
    if not trabajador.firma_digital:
        faltantes.append("del trabajador")
    if not pm or not pm.firma_digital:
        faltantes.append("del jefe directo")
    if not rrhh.firma_digital:
        faltantes.append("de Recursos Humanos")

    if faltantes:
        mensaje = "❌ No se puede completar la aprobación. Faltan las firmas " + \
            ", ".join(faltantes) + "."
        messages.error(request, mensaje)
        return redirect('rrhh:revisar_rrhh')

    # Aprobación y cambio de estado
    solicitud.estatus = 'aprobada'
    solicitud.aprobado_por_rrhh = rrhh
    solicitud.save()

    try:
        generar_pdf_solicitud_vacaciones(solicitud)
        messages.success(
            request, "✅ Solicitud aprobada y documento generado correctamente.")
    except Exception as e:
        print(f"⚠️ Error al generar el PDF: {e}")
        messages.warning(
            request, f"Solicitud aprobada, pero hubo un error al generar el documento PDF: {e}")

    # 🔔 Notificar al trabajador
    crear_notificacion(
        usuario=trabajador,
        mensaje="🎉 Tu solicitud de vacaciones fue aprobada por RRHH.",
        url=reverse('rrhh:mis_vacaciones'),
        tipo='success'
    )

    return redirect('rrhh:revisar_rrhh')


@staff_member_required
@rol_requerido('admin', 'rrhh')
def eliminar_solicitud_vacaciones_admin(request, pk):
    # Seguridad extra por si acaso alguien sin rol llega hasta aquí
    if not request.user.es_rrhh and not request.user.es_admin_general:
        messages.error(
            request, "No tienes permisos para eliminar esta solicitud.")
        return redirect('dashboard_admin:vacaciones_admin')

    solicitud = get_object_or_404(SolicitudVacaciones, pk=pk)

    if request.method == 'POST':
        try:
            # Elimina el archivo PDF si existe
            if solicitud.archivo_pdf and solicitud.archivo_pdf.name:
                solicitud.archivo_pdf.delete(save=False)

            # Elimina la solicitud
            solicitud.delete()
            messages.success(request, "Solicitud eliminada correctamente.")
        except Exception as e:
            messages.error(request, f"Ocurrió un error al eliminar: {e}")

        return redirect('dashboard_admin:vacaciones_admin')

    messages.warning(request, "La eliminación debe hacerse mediante POST.")
    return redirect('dashboard_admin:vacaciones_admin')


@rol_requerido('admin', 'rrhh')
def subir_documento_trabajador(request):
    if request.method == 'POST':
        form = DocumentoTrabajadorForm(request.POST, request.FILES)
        if form.is_valid():
            trabajador = form.cleaned_data['trabajador']
            tipo = form.cleaned_data['tipo_documento']
            archivo = form.cleaned_data['archivo']
            fecha_emision = form.cleaned_data['fecha_emision']
            fecha_vencimiento = form.cleaned_data['fecha_vencimiento']

            url = reverse('rrhh:mis_documentos')

            # Verificar si ya existe
            existente = DocumentoTrabajador.objects.filter(
                trabajador=trabajador, tipo_documento=tipo
            ).first()

            if existente:
                # Reemplazar el archivo
                existente.archivo = archivo
                existente.fecha_emision = fecha_emision
                existente.fecha_vencimiento = fecha_vencimiento
                existente.save()
                messages.success(
                    request, '📄 Documento reemplazado correctamente.')

                crear_notificacion(
                    usuario=trabajador,
                    mensaje=f"Se ha reemplazado tu documento '{tipo}'.",
                    url=url
                )
            else:
                form.save()
                messages.success(request, '📄 Documento subido correctamente.')

                crear_notificacion(
                    usuario=trabajador,
                    mensaje=f"Se ha subido un nuevo documento '{tipo}' a tu perfil.",
                    url=url
                )

            return redirect('rrhh:listado_documentos')
    else:
        form = DocumentoTrabajadorForm()

    return render(request, 'rrhh/subir_documento_trabajador.html', {'form': form})


def calcular_estado_documento(doc):
    if not doc or not doc.archivo or not doc.archivo.name:
        return "Faltante"

    if not doc.fecha_vencimiento:
        return "Faltante"

    hoy = date.today()

    if doc.fecha_vencimiento < hoy:
        return "Vencido"
    elif (doc.fecha_vencimiento - hoy).days <= 7:
        return "Por vencer"
    return "Vigente"


@staff_member_required
@rol_requerido('admin', 'rrhh', 'pm')
def listado_documentos_trabajador(request):
    filtro_nombre = request.GET.get('trabajador', '').strip()
    filtro_tipo = request.GET.get('tipo', '')
    filtro_fecha = request.GET.get('fecha', '')
    filtro_estado = request.GET.get('estado', '')

    documentos = DocumentoTrabajador.objects.select_related(
        'trabajador', 'tipo_documento').all()

    # Aplicar filtros
    if filtro_nombre:
        documentos = documentos.filter(
            Q(trabajador__nombres__icontains=filtro_nombre) |
            Q(trabajador__apellidos__icontains=filtro_nombre)
        )
    if filtro_tipo:
        documentos = documentos.filter(tipo_documento__id=filtro_tipo)
    if filtro_fecha:
        documentos = documentos.filter(fecha_vencimiento=filtro_fecha)

    # Cargar todos los tipos de documentos para los filtros
    tipos = TipoDocumento.objects.all()

    data = []
    trabajadores_vistos = set()

    for doc in documentos:
        estado = calcular_estado_documento(doc)

        # Filtrar por estado después de calcularlo
        if filtro_estado and estado != filtro_estado:
            continue

        trabajador_id = doc.trabajador.id

        # Agrupar documentos por trabajador
        if trabajador_id not in trabajadores_vistos:
            trabajadores_vistos.add(trabajador_id)
            data.append({
                "trabajador": doc.trabajador,
                "documentos": []
            })

        # Agregar documento al trabajador correspondiente
        for entrada in data:
            if entrada["trabajador"].id == trabajador_id:
                entrada["documentos"].append({
                    "tipo": doc.tipo_documento,
                    "doc": doc,
                    "estado": estado
                })

    return render(request, 'rrhh/listado_documentos_trabajador.html', {
        "data": data,
        "tipos": tipos,
        "filtro_nombre": filtro_nombre,
        "filtro_tipo": filtro_tipo,
        "filtro_fecha": filtro_fecha,
        "filtro_estado": filtro_estado,
    })


@staff_member_required
@rol_requerido('admin', 'rrhh', 'pm')
def crear_tipo_documento(request):
    tipo_id = request.GET.get('editar')
    tipo_a_editar = None

    if tipo_id:
        tipo_a_editar = get_object_or_404(TipoDocumento, pk=tipo_id)
        form = TipoDocumentoForm(request.POST or None, instance=tipo_a_editar)
    else:
        form = TipoDocumentoForm(request.POST or None)

    if request.method == 'POST':
        if form.is_valid():
            form.save()
            messages.success(
                request, "Tipo de documento actualizado correctamente." if tipo_a_editar else "Tipo de documento creado correctamente.")
            return redirect('rrhh:crear_tipo_documento')
        else:
            messages.error(request, "Error al guardar el tipo de documento.")

    tipos = TipoDocumento.objects.all()
    return render(request, 'rrhh/crear_tipo_documento.html', {
        'form': form,
        'tipos': tipos,
        'editando': tipo_a_editar
    })


@staff_member_required
@rol_requerido('admin', 'rrhh', 'pm')
def reemplazar_documento(request, documento_id):
    documento = get_object_or_404(DocumentoTrabajador, pk=documento_id)

    if request.method == 'POST':
        form = ReemplazoDocumentoForm(request.POST, request.FILES)
        if form.is_valid():
            nuevo_archivo = form.cleaned_data['archivo']

            # Eliminar archivo anterior en Cloudinary
            if documento.archivo:
                public_id = documento.archivo.name.rsplit('.', 1)[0]
                cloudinary.uploader.destroy(public_id, invalidate=True)

            # Guardar nuevo archivo
            identidad = documento.trabajador.identidad
            tipo_slug = slugify(documento.tipo_documento.nombre)
            filename = f"{tipo_slug}.pdf"
            path = f"Documentos de los trabajadores/{identidad}/{filename}"
            documento.archivo.save(path, ContentFile(nuevo_archivo.read()))

            # Actualizar fechas
            documento.fecha_emision = form.cleaned_data['fecha_emision']
            documento.fecha_vencimiento = form.cleaned_data['fecha_vencimiento']
            documento.save()

            messages.success(request, "Documento reemplazado correctamente.")
            return redirect('rrhh:listado_documentos')
        else:
            messages.error(request, "Hubo un error al subir el documento.")
    else:
        form = ReemplazoDocumentoForm()

    return render(request, 'rrhh/reemplazar_documento.html', {
        'form': form,
        'documento': documento
    })


@staff_member_required
@rol_requerido('admin', 'rrhh', 'pm')
def exportar_documentos_excel(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Documentos Trabajadores"

    # Cabeceras
    headers = [
        "Trabajador",
        "Identidad",
        "Correo",
        "Tipo de documento",
        "Fecha de carga",
        "Fecha de emisión",
        "Fecha de expiración",
        "Estado"
    ]
    ws.append(headers)

    documentos = DocumentoTrabajador.objects.select_related(
        'trabajador', 'tipo_documento')

    for doc in documentos:
        estado = calcular_estado_documento(doc)
        ws.append([
            doc.trabajador.get_full_name(),
            doc.trabajador.identidad,
            doc.trabajador.email,
            doc.tipo_documento.nombre,
            doc.creado.strftime('%Y-%m-%d') if doc.creado else "—",
            doc.fecha_emision.strftime(
                '%Y-%m-%d') if doc.fecha_emision else "—",
            doc.fecha_vencimiento.strftime(
                '%Y-%m-%d') if doc.fecha_vencimiento else "—",
            estado
        ])

    # Ajustar el ancho de columnas automáticamente
    for col_num, _ in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(col_num)].width = 25

    # Preparar archivo Excel para descarga
    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename={smart_str("documentos_trabajadores.xlsx")}'
    wb.save(response)
    return response


@login_required(login_url='usuarios:login')
@rol_requerido('usuario')
@autorizacion_movil
def mis_documentos(request):
    documentos = DocumentoTrabajador.objects.filter(trabajador=request.user)
    documentos_info = []

    for doc in documentos:
        documentos_info.append({
            "tipo": doc.tipo_documento.nombre,
            "archivo": doc.archivo,
            "fecha_emision": doc.fecha_emision,
            "fecha_vencimiento": doc.fecha_vencimiento,
            "estado": calcular_estado_documento(doc)
        })

    if request.rrhh_movil:
        return responder({"documentos": [{
            "tipo": documento["tipo"], "estado": documento["estado"],
            "emision": fecha_movil(documento["fecha_emision"], "%d/%m/%Y"),
            "vence": fecha_movil(documento["fecha_vencimiento"], "%d/%m/%Y"),
            "archivo": documento["archivo"].url if documento["archivo"] else None,
        } for documento in documentos_info]})

    return render(request, 'rrhh/mis_documentos.html', {
        "documentos": documentos_info
    })


@staff_member_required
@rol_requerido('admin', 'rrhh', 'pm')
def eliminar_documento(request, id):
    documento = get_object_or_404(DocumentoTrabajador, id=id)

    if request.method == 'POST':
        try:
            if documento.archivo and documento.archivo.name:
                documento.archivo.delete(save=False)
            documento.delete()
            messages.success(
                request, "El documento fue eliminado correctamente.")
        except Exception as e:
            messages.error(
                request, f"Ocurrió un error al eliminar el documento: {e}")

        return redirect('rrhh:listado_documentos_trabajador')

    # Evita eliminar por GET accidental
    messages.error(request, "La eliminación debe hacerse mediante POST.")
    return redirect('rrhh:listado_documentos_trabajador')


@staff_member_required
@rol_requerido('admin', 'rrhh', 'pm')
def eliminar_tipo_documento(request, pk):
    tipo = get_object_or_404(TipoDocumento, pk=pk)

    if request.method == 'POST':
        try:
            tipo.delete()
            messages.success(
                request, "✅ Tipo de documento eliminado correctamente.")
        except Exception as e:
            messages.error(request, f"❌ Error al eliminar: {e}")
        return redirect('rrhh:crear_tipo_documento')

    messages.warning(request, "⚠️ La eliminación debe hacerse mediante POST.")
    return redirect('rrhh:crear_tipo_documento')


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def listar_firmas(request):
    usuarios = CustomUser.objects.all()
    puede_gestionar = request.user.es_admin_general or request.user.es_rrhh
    if puede_gestionar and settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA:
        autorizacion = AutorizacionDocumentacionLaboral.objects.filter(trabajador_id=OuterRef("pk"))
        usuarios = usuarios.annotate(
            modalidad_documental=Subquery(autorizacion.values("modalidad")[:1]),
            respaldo_documental_id=Subquery(autorizacion.values("respaldo_contractual_id")[:1]),
        )
        if settings.RRHH_REGISTRO_HUELLA_HABILITADO:
            huellas = RegistroHuellaLaboral.objects.filter(trabajador_id=OuterRef("pk"))
            usuarios = usuarios.annotate(
                tiene_huella=Exists(huellas.filter(revocado_en__isnull=True)),
                huella_vigente=Exists(huellas.filter(revocado_en__isnull=True, vence_el__gte=timezone.localdate())),
                respaldo_huella_id=Subquery(huellas.order_by("-registrado_en", "-pk").values("respaldo_id")[:1]),
            )
    return render(request, 'rrhh/listar_firmas.html', {
        'usuarios': usuarios,
        'puede_gestionar': puede_gestionar,
        'autorizacion_documental_habilitada': settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA,
    })


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def eliminar_firma(request, user_id):
    user = get_object_or_404(CustomUser, id=user_id)

    if user.firma_digital and user.firma_digital.name:
        try:
            # Imprimir ruta solo para depurar (puedes quitar esto después)
            print("Eliminando firma:", user.firma_digital.name)

            # Eliminar solo el archivo exacto
            user.firma_digital.delete(save=False)
            user.firma_digital = None
            user.save(update_fields=['firma_digital'])

            messages.success(
                request, f"Firma eliminada para {user.get_full_name()}.")

        except Exception as e:
            messages.error(request, f"No se pudo eliminar la firma: {e}")
    else:
        messages.info(request, "Este usuario no tiene una firma registrada.")

    return redirect('rrhh:listar_firmas')


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def registrar_firma_admin(request, user_id):
    from usuarios.models import CustomUser  # Asegúrate de importar el modelo
    # Acceso validado por rol_requerido.

    usuario = CustomUser.objects.get(id=user_id)
    try:
        redireccion = request.GET.get('next') or reverse('rrhh:listar_firmas')
    except NoReverseMatch:
        redireccion = '/dashboard_admin/'  # Fallback por si algo falla

    if request.method == 'POST':
        if 'eliminar_firma' in request.POST:
            if usuario.firma_digital:
                usuario.firma_digital.delete(save=True)
                messages.success(request, "Firma eliminada correctamente.")
            return redirect(request.path)

        data_url = request.POST.get('firma_digital')
        try:
            content = ContentFile(decodificar_firma_png(data_url))
            nombre_archivo = f"firmas/usuario_{usuario.id}_firma.png"

            if usuario.firma_digital and usuario.firma_digital.storage.exists(usuario.firma_digital.name):
                usuario.firma_digital.delete(save=False)

            usuario.firma_digital.save(nombre_archivo, content, save=True)
            messages.success(request, "Firma registrada correctamente.")
            return redirect(redireccion)

        except ValidationError as error:
            messages.error(request, error.message)
            return redirect(request.get_full_path())
        except Exception as e:
            messages.error(request, f"Error al guardar firma: {e}")
            return redirect(request.path)

    # 👇 ESTA LÍNEA ES CLAVE PARA EVITAR TU ERROR
    return render(request, 'liquidaciones/registrar_firma.html', {
        'tecnico': usuario,
        'base_template': 'dashboard_admin/base.html',
        'volver_firmas_url': reverse('rrhh:listar_firmas'),
        'huella_url': reverse('rrhh:registrar_huella', args=[usuario.pk])
        if request.user.es_admin_general or request.user.es_rrhh else '',
    })


@staff_member_required
@rol_requerido('rrhh', 'admin', 'pm')
def editar_cronograma_pago(request, usuario_id):
    return redirect('rrhh:cronograma_pago_admin')


@login_required(login_url='usuarios:login')
@rol_requerido('usuario')
def ver_cronograma_pago(request):
    cronograma = CronogramaPago.objects.first()
    if cronograma is None:
        return render(request, "rrhh/ver_cronograma_pago.html")

    cronograma_mensual = []
    meses = [
        'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
        'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'
    ]

    for mes in meses:
        texto = getattr(cronograma, f"{mes}_texto")
        fecha = getattr(cronograma, f"{mes}_fecha")

        # Convertir texto a fecha si es string válido
        if texto:
            try:
                desde = datetime.strptime(texto, "%Y-%m-%d").date()
            except ValueError:
                desde = None
        else:
            desde = None

        cronograma_mensual.append({
            "mes": mes.capitalize(),
            "desde": desde,
            "hasta": fecha
        })

    context = {
        "cronograma": cronograma,
        "cronograma_mensual": cronograma_mensual
    }
    return render(request, "rrhh/ver_cronograma_pago.html", context)


@staff_member_required
@rol_requerido('admin', 'rrhh', 'pm')
def cronograma_pago_admin(request):
    cronograma = CronogramaPago.objects.filter(pk=1).first() or CronogramaPago(pk=1)
    meses = [
        "enero", "febrero", "marzo", "abril", "mayo", "junio",
        "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"
    ]

    if request.method == "POST":
        for mes in meses:
            texto = request.POST.get(f"{mes}_texto", "").strip()
            fecha_str = request.POST.get(f"{mes}_fecha", "").strip()

            setattr(cronograma, f"{mes}_texto", texto)

            if fecha_str:
                try:
                    fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
                except ValueError:
                    fecha = None
            else:
                fecha = None

            setattr(cronograma, f"{mes}_fecha", fecha)

        cronograma.save()
        messages.success(request, "Cronograma actualizado correctamente.")
        return redirect('rrhh:cronograma_pago_admin')

    datos_meses = []
    for mes in meses:
        datos_meses.append({
            'nombre': mes,
            'texto': getattr(cronograma, f"{mes}_texto") or '',
            'fecha': getattr(cronograma, f"{mes}_fecha").strftime('%Y-%m-%d') if getattr(cronograma, f"{mes}_fecha") else '',
        })

    return render(request, 'rrhh/cronograma_pago_admin.html', {
        'cronograma': cronograma,
        'datos_meses': datos_meses
    })


@login_required(login_url='usuarios:login')
@rol_requerido('usuario')
def listar_adelantos_usuario(request):
    usuario = request.user

    ficha = FichaIngreso.objects.filter(usuario=usuario).first()
    hoy = date.today()
    sueldo_disponible = 0
    adelanto_mes = None

    if ficha and ficha.sueldo_base:
        maximo = ficha.sueldo_base * Decimal('0.5')
        total_aprobado = SolicitudAdelanto.objects.filter(
            trabajador=usuario,
            estado='aprobada',
            fecha_solicitud__month=hoy.month,
            fecha_solicitud__year=hoy.year
        ).aggregate(total=Sum('monto_aprobado'))['total'] or 0

        sueldo_disponible = int(maximo - total_aprobado)
        if sueldo_disponible < 0:
            sueldo_disponible = 0
    else:
        messages.error(
            request, "No tienes ficha de ingreso registrada con sueldo base.")
        sueldo_disponible = 0
        adelanto_mes = True  # bloquea el formulario

    # Bloquear si ya tiene solicitud aprobada este mes
    adelanto_mes = SolicitudAdelanto.objects.filter(
        trabajador=usuario,
        estado='aprobada',
        fecha_solicitud__month=hoy.month,
        fecha_solicitud__year=hoy.year
    ).exists()

    if request.method == 'POST':
        form = SolicitudAdelantoForm(
            request.POST, trabajador=usuario, monto_maximo=sueldo_disponible)
        # form = SolicitudAdelantoForm(request.POST, trabajador=usuario)
        if form.is_valid():
            monto_solicitado = form.cleaned_data['monto_solicitado']

            solicitud = form.save(commit=False)
            solicitud.trabajador = usuario
            solicitud.estado = 'pendiente_pm'
            solicitud.save()

            if monto_solicitado > sueldo_disponible:
                request.session['adelanto_supera_monto'] = True
            else:
                messages.success(request, "Solicitud enviada correctamente.")

            return redirect('rrhh:listar_adelantos_usuario')
    else:
        # form = SolicitudAdelantoForm(trabajador=usuario)
        form = SolicitudAdelantoForm(
            trabajador=usuario, monto_maximo=sueldo_disponible)

    if request.session.pop('adelanto_supera_monto', False):
        messages.warning(
            request,
            "El monto solicitado supera el disponible. Tu solicitud quedará sujeta a aprobación."
        )

    solicitudes = SolicitudAdelanto.objects.filter(
        trabajador=usuario).order_by('-fecha_solicitud')

    return render(request, 'rrhh/listar_adelantos_usuario.html', {
        'form': form,
        'sueldo_disponible': sueldo_disponible,
        'solicitudes': solicitudes,
        'bloqueado': adelanto_mes,
    })


@staff_member_required
@rol_requerido('pm', 'admin')
def aprobar_adelanto_pm(request, id):
    solicitud = get_object_or_404(SolicitudAdelanto, id=id)

    if solicitud.estado != 'pendiente_pm':
        messages.warning(
            request, "Esta solicitud ya fue gestionada por el PM.")
        return redirect('rrhh:listar_adelanto_admin')

    solicitud.estado = 'pendiente_rrhh'
    solicitud.aprobado_por_pm = request.user
    solicitud.save()

    messages.success(
        request, "Solicitud aprobada correctamente y enviada a RRHH.")
    return redirect('rrhh:listar_adelanto_admin')


@staff_member_required
@rol_requerido('pm', 'rrhh', 'admin')
def rechazar_adelanto_pm(request, id):
    solicitud = get_object_or_404(SolicitudAdelanto, id=id)

    if request.method == 'POST':
        motivo = request.POST.get('motivo_rechazo', '').strip()

        if not motivo:
            messages.error(request, "Debes indicar un motivo de rechazo.")
            return redirect(request.META.get('HTTP_REFERER', 'rrhh:listar_adelanto_admin'))

        if solicitud.estado == 'pendiente_pm':
            solicitud.estado = 'rechazada_pm'
        elif solicitud.estado == 'pendiente_rrhh':
            solicitud.estado = 'rechazada_rrhh'

        solicitud.motivo_rechazo = motivo
        solicitud.save()
        messages.success(request, "Solicitud rechazada correctamente.")
        return redirect('rrhh:listar_adelanto_admin')


@staff_member_required
@rol_requerido('rrhh', 'admin')
def aprobar_adelanto_rrhh(request, id):
    solicitud = get_object_or_404(SolicitudAdelanto, id=id)

    if request.method == 'POST':
        form = AprobacionAdelantoForm(request.POST, request.FILES)
        if form.is_valid():
            trabajador = solicitud.trabajador
            pm = solicitud.aprobado_por_pm
            rrhh = request.user

            # 🔒 Validar firmas
            errores = []
            if not trabajador.firma_digital:
                errores.append(
                    f"El trabajador {trabajador.get_full_name()} no tiene firma registrada.")
            if not pm or not pm.firma_digital:
                errores.append("El PM responsable no tiene firma registrada.")
            if not rrhh.firma_digital:
                errores.append("Tú como RRHH no tienes firma registrada.")

            if errores:
                for error in errores:
                    messages.error(request, error)
                return redirect(request.path)

            # ✅ Si todos tienen firma, continuar con la aprobación
            monto_final = form.cleaned_data['monto_aprobado']
            comprobante = form.cleaned_data['comprobante']

            solicitud.comprobante_transferencia = comprobante
            solicitud.monto_aprobado = monto_final
            solicitud.estado = 'aprobada'
            solicitud.aprobado_por_rrhh = rrhh
            solicitud.motivo_rechazo = ''  # Limpiar motivo anterior

            try:
                generar_pdf_solicitud_adelanto(solicitud)
            except Exception as e:
                messages.error(
                    request, f"No se pudo generar la planilla PDF: {e}")
                return redirect(request.path)

            solicitud.save()
            messages.success(
                request, "Solicitud aprobada y planilla generada correctamente.")
            return redirect('rrhh:listar_adelanto_admin')
        else:
            messages.error(request, "Formulario inválido. Revise los campos.")
    else:
        form = AprobacionAdelantoForm()

    return render(request, 'rrhh/aprobar_adelanto_rrhh.html', {
        'solicitud': solicitud,
        'form': form,
    })


@staff_member_required
@rol_requerido('admin', 'rrhh', 'pm')
def listar_adelanto_admin(request):
    solicitudes = SolicitudAdelanto.objects.select_related('trabajador')

    busqueda = request.GET.get('busqueda')
    mes = request.GET.get('mes')
    año = request.GET.get('año')

    if busqueda:
        solicitudes = solicitudes.filter(
            Q(trabajador__nombres__icontains=busqueda) |
            Q(trabajador__identidad__icontains=busqueda)
        )
    if mes:
        solicitudes = solicitudes.filter(fecha_solicitud__month=mes)
    if año:
        solicitudes = solicitudes.filter(fecha_solicitud__year=año)

    solicitudes = solicitudes.order_by('-fecha_solicitud')
    meses = [
        (1, 'enero'), (2, 'febrero'), (3, 'marzo'), (4, 'abril'),
        (5, 'mayo'), (6, 'junio'), (7, 'julio'), (8, 'agosto'),
        (9, 'septiembre'), (10, 'octubre'), (11, 'noviembre'), (12, 'diciembre')
    ]
    años = SolicitudAdelanto.objects.dates('fecha_solicitud', 'year').distinct(
    ).values_list('fecha_solicitud__year', flat=True)

    return render(request, 'rrhh/listar_adelanto_admin.html', {
        'solicitudes': solicitudes,
        'meses': meses,
        'años': años,
    })


@staff_member_required
@rol_requerido('admin', 'rrhh')
def eliminar_adelanto_admin(request, id):
    solicitud = get_object_or_404(SolicitudAdelanto, id=id)

    if request.user.rol == 'rrhh' and not solicitud.puede_editar_rrhh:
        messages.error(
            request, "No tienes permiso para eliminar esta solicitud.")
        return redirect('rrhh:listar_adelanto_admin')

    if request.method == 'POST':
        # 🧹 Eliminar archivos de Cloudinary si existen
        if solicitud.comprobante_transferencia and solicitud.comprobante_transferencia.name:
            solicitud.comprobante_transferencia.delete(save=False)

        if solicitud.planilla_pdf and solicitud.planilla_pdf.name:
            solicitud.planilla_pdf.delete(save=False)

        solicitud.delete()
        messages.success(
            request, "Solicitud y archivos eliminados correctamente.")
        return redirect('rrhh:listar_adelanto_admin')

    return render(request, 'rrhh/eliminar_adelanto_admin.html', {
        'solicitud': solicitud
    })


@staff_member_required
@rol_requerido('admin', 'rrhh')
def editar_adelanto_admin(request, id):
    solicitud = get_object_or_404(SolicitudAdelanto, id=id)

    if request.user.rol == 'rrhh' and not solicitud.puede_editar_rrhh:
        messages.error(
            request, "No tienes permiso para editar esta solicitud.")
        return redirect('rrhh:listar_adelanto_admin')

    monto_anterior = solicitud.monto_aprobado

    if request.method == 'POST':
        form = SolicitudAdelantoAdminForm(
            request.POST,
            request.FILES,
            instance=solicitud,
            trabajador=solicitud.trabajador,
            usuario_actual=request.user
        )

        reemplazar_comprobante = 'comprobante_transferencia' in request.FILES

        if form.is_valid():
            solicitud_editada = form.save(commit=False)
            nuevo_monto = solicitud_editada.monto_aprobado

            # ✅ Mantener estado y aprobadores actuales
            solicitud_editada.estado = solicitud.estado
            solicitud_editada.aprobado_por_pm = solicitud.aprobado_por_pm
            solicitud_editada.aprobado_por_rrhh = solicitud.aprobado_por_rrhh

            # 🧾 Reemplazar comprobante si se subió uno nuevo
            if reemplazar_comprobante:
                if solicitud.comprobante_transferencia and solicitud.comprobante_transferencia.storage.exists(solicitud.comprobante_transferencia.name):
                    solicitud.comprobante_transferencia.delete(save=False)

                solicitud_editada.comprobante_transferencia = request.FILES.get(
                    'comprobante_transferencia')

            # 🧾 Verificar si el monto cambió y debe regenerarse PDF
            regenerar_pdf = nuevo_monto != monto_anterior

            if regenerar_pdf:
                if solicitud.planilla_pdf and solicitud.planilla_pdf.storage.exists(solicitud.planilla_pdf.name):
                    solicitud.planilla_pdf.delete(save=False)
                solicitud_editada.planilla_pdf = None

            solicitud_editada.save()

            if regenerar_pdf:
                try:
                    generar_pdf_solicitud_adelanto(solicitud_editada)
                    messages.success(
                        request, "PDF regenerado con el nuevo monto.")
                except Exception as e:
                    messages.warning(
                        request, f"El nuevo PDF no pudo generarse: {e}"
                    )

            messages.success(request, "Solicitud actualizada correctamente.")
            return redirect('rrhh:listar_adelanto_admin')
        else:
            messages.error(request, "Formulario inválido.")
    else:
        form = SolicitudAdelantoAdminForm(
            instance=solicitud,
            trabajador=solicitud.trabajador,
            usuario_actual=request.user
        )

    return render(request, 'rrhh/editar_adelanto.html', {
        'form': form,
        'solicitud': solicitud
    })


@login_required(login_url='usuarios:login')
@rol_requerido('usuario')
def eliminar_adelanto_usuario(request, pk):
    solicitud = get_object_or_404(
        SolicitudAdelanto, pk=pk, trabajador=request.user)

    if request.method == 'POST':
        solicitud.delete()
        messages.success(request, "Solicitud eliminada correctamente.")
        return redirect('rrhh:listar_adelantos_usuario')

    return render(request, 'rrhh/eliminar_adelanto_usuario.html', {'solicitud': solicitud})


@login_required(login_url='usuarios:login')
@rol_requerido('usuario')
def editar_adelanto_usuario(request, pk):
    solicitud = get_object_or_404(
        SolicitudAdelanto, pk=pk, trabajador=request.user
    )

    # ✅ Permitimos editar si está en pendiente o ha sido rechazada en cualquier etapa
    estados_permitidos = ['pendiente_pm', 'rechazada_pm',
                          'rechazada_rrhh', 'rechazada_usuario']
    if solicitud.estado not in estados_permitidos:
        messages.error(
            request,
            "Solo puedes editar solicitudes en estado 'pendiente por aprobación PM' o que hayan sido rechazadas."
        )
        return redirect('rrhh:listar_adelantos_usuario')

    if request.method == 'POST':
        form = SolicitudAdelantoForm(request.POST, instance=solicitud)
        if form.is_valid():
            solicitud_editada = form.save(commit=False)

            # ✅ Si fue rechazada, borramos el motivo
            if solicitud.estado in ['rechazada_pm', 'rechazada_rrhh', 'rechazada_usuario']:
                solicitud_editada.motivo_rechazo = ""

            # Reiniciar el flujo
            solicitud_editada.estado = 'pendiente_pm'  # Reinicia el flujo
            solicitud_editada.monto_aprobado = None
            solicitud_editada.aprobado_por_pm = None
            solicitud_editada.aprobado_por_rrhh = None
            solicitud_editada.planilla_pdf = None
            solicitud_editada.comprobante_transferencia = None

            solicitud_editada.save()

            messages.success(
                request, "Solicitud editada correctamente. Vuelve a revisión del PM."
            )
            return redirect('rrhh:listar_adelantos_usuario')
    else:
        form = SolicitudAdelantoForm(instance=solicitud)

    return render(request, 'rrhh/editar_adelanto_usuario.html', {
        'form': form,
        'solicitud': solicitud
    })


@staff_member_required
@rol_requerido('rrhh', 'admin')
def rechazar_adelanto_rrhh(request, solicitud_id):
    solicitud = get_object_or_404(SolicitudAdelanto, id=solicitud_id)
    if request.method == 'POST':
        motivo = request.POST.get('motivo_rechazo', '')
        solicitud.estado = 'rechazada_rrhh'
        solicitud.motivo_rechazo = motivo
        solicitud.save()
        messages.success(request, "Solicitud rechazada por RRHH.")
    return redirect('rrhh:listar_adelanto_admin')


@staff_member_required
@rol_requerido('admin')
def activar_edicion_rrhh(request, id):
    solicitud = get_object_or_404(SolicitudAdelanto, id=id)
    solicitud.puede_editar_rrhh = not solicitud.puede_editar_rrhh
    solicitud.save()
    estado = "activada" if solicitud.puede_editar_rrhh else "desactivada"
    messages.success(request, f"Edición para RRHH {estado} correctamente.")
    return redirect('rrhh:listar_adelanto_admin')
