from django.http import Http404
import base64
import calendar
import logging
import os
import uuid
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin

import fitz  # PyMuPDF
import requests
from dal import autocomplete
from django.conf import settings
from rrhh.mobile import autorizacion_movil, fecha as fecha_movil, responder

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core import signing
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.paginator import Paginator
from django.db.models import CharField, Exists, F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Cast, Concat
from django.db import OperationalError, connection, transaction
from django.http import (FileResponse, Http404, HttpResponse,
                         HttpResponseBadRequest, JsonResponse)
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import urlencode
from django.utils.timezone import now
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django_select2.views import AutoResponseView
from PIL import Image

from liquidaciones.firmas import decodificar_firma_png
from rrhh.views_huella import leer_huella_laboral

from liquidaciones.forms import CargaMasivaLiquidacionesForm
from liquidaciones.models import Liquidacion
from rrhh.entrega_documental import MAX_BYTES_CORREO, programar_envio_liquidacion, registrar_ejemplar
from rrhh.models import AutorizacionDocumentacionLaboral, EntregaDocumentacionLaboral, RegistroHuellaLaboral
from usuarios.decoradores import rol_requerido
from usuarios.models import CustomUser, FirmaRepresentanteLegal
# 👈 Asegúrate de que esté bien importado
from usuarios.utils import crear_notificacion

from . import views
from .forms import CargaMasivaLiquidacionesForm, LiquidacionForm, RectificarLiquidacionForm
from .models import Liquidacion, RectificacionLiquidacion, ruta_archivo_firmado, ruta_archivo_sin_firmar
from .utils_pdf import extraer_paginas_liquidaciones, rut_clave

User = get_user_model()
logger = logging.getLogger(__name__)


ROLES_RECTIFICAR_LIQUIDACION = ('admin', 'pm', 'rrhh', 'facturacion')


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def admin_lista_liquidaciones(request):
    try:
        # Base queryset
        qs = Liquidacion.objects.select_related('tecnico').order_by('-año', '-mes')
        entregas = EntregaDocumentacionLaboral.objects.filter(
            trabajador_id=OuterRef("tecnico_id"),
            origen=Concat(Value("liquidacion:"), Cast(OuterRef("pk"), CharField())),
        )
        revisiones = RectificacionLiquidacion.objects.filter(liquidacion_id=OuterRef("pk"))
        qs = qs.annotate(fecha_rectificacion=Subquery(revisiones.values("fecha")[:1]))
        qs = qs.annotate(
            tiene_entregas=Exists(entregas),
            estado_entrega=Subquery(entregas.values("estado")[:1]),
            fecha_entrega_registrada=Subquery(entregas.values("registrada_en")[:1]),
        )

        # === Filtros por GET ===
        nombre  = request.GET.get('nombre', '').strip()
        mes     = request.GET.get('mes', '').strip()
        anio    = request.GET.get('anio', '').strip()       # parámetro sin ñ
        firmado = request.GET.get('firmado', '').strip()    # 'si', 'no' o ''

        if nombre:
            qs = qs.filter(
                Q(tecnico__first_name__icontains=nombre) |
                Q(tecnico__last_name__icontains=nombre) |
                Q(tecnico__username__icontains=nombre) |
                Q(tecnico__identidad__icontains=nombre)
            )

        if mes:
            qs = qs.filter(mes=mes)

        if anio:
            qs = qs.filter(año=anio)

        if firmado == 'si':
            qs = qs.filter(firmada=True)
        elif firmado == 'no':
            qs = qs.filter(firmada=False)

        # === Paginación ===
        cantidad = request.GET.get('cantidad', '20')
        try:
            cantidad_int = int(cantidad)
        except ValueError:
            cantidad_int = 20

        paginator = Paginator(qs, cantidad_int)
        page_number = request.GET.get('page') or 1
        pagina = paginator.get_page(page_number)
        for liquidacion in pagina:
            liquidacion.nombre_mes = MESES_ESPANOL.get(liquidacion.mes, liquidacion.mes)
            if (liquidacion.fecha_rectificacion and liquidacion.fecha_entrega_registrada
                    and liquidacion.fecha_entrega_registrada < liquidacion.fecha_rectificacion):
                liquidacion.estado_entrega = None

        # Opciones para selects (todas las liquidaciones)
        meses = Liquidacion.objects.order_by('mes').values_list('mes', flat=True).distinct()
        años = Liquidacion.objects.order_by('-año').values_list('año', flat=True).distinct()

        filtros = {
            "nombre":  nombre,
            "mes":     mes,
            "anio":    anio,
            "firmado": firmado,
        }

        return render(request, 'liquidaciones/admin_lista.html', {
            "pagina":   pagina,
            "cantidad": str(cantidad_int),
            "filtros":  filtros,
            "meses":    meses,
            "años":     años,
            "autorizacion_documental_habilitada": settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA,
            "puede_rectificar": request.user.is_superuser or request.user.roles.filter(
                nombre__in=ROLES_RECTIFICAR_LIQUIDACION
            ).exists(),
        })

    except Exception as e:
        logger.error(f"[admin_lista_liquidaciones] Error: {e}")
        return HttpResponse(f"Error 500: {e}", status=500)


@login_required
@autorizacion_movil
def listar_liquidaciones(request):
    usuario = request.user

    # Base queryset: solo las del técnico
    qs = Liquidacion.objects.filter(tecnico=usuario).order_by('-año', '-mes')

    # === Filtros por GET ===
    mes    = request.GET.get('mes', '').strip()
    anio   = request.GET.get('anio', '').strip()      # sin ñ en el parámetro
    estado = request.GET.get('estado', '').strip()    # 'firmadas', 'pendientes' o ''

    if mes.isascii() and mes.isdecimal() and len(mes) <= 2:
        qs = qs.filter(mes=mes)

    if anio.isascii() and anio.isdecimal() and len(anio) <= 4:
        qs = qs.filter(año=anio)

    if estado in ('firmada', 'firmadas'):
        estado = 'firmadas'
        qs = qs.filter(firmada=True)
    elif estado in ('pendiente', 'pendientes'):
        estado = 'pendientes'
        qs = qs.filter(firmada=False)

    # === Paginación ===
    cantidad = request.GET.get('cantidad', '20')
    cantidad_int = int(cantidad) if cantidad in {'10', '20', '50', '100'} else 20

    paginator   = Paginator(qs, cantidad_int)
    page_number = request.GET.get('page') or 1
    pagina      = paginator.get_page(page_number)

    # Opciones para selects (todas las liquidaciones del usuario)
    años = Liquidacion.objects.filter(tecnico=usuario).order_by('-año').values_list('año', flat=True).distinct()
    for liquidacion in pagina:
        liquidacion.nombre_mes = MESES_ESPANOL.get(liquidacion.mes, liquidacion.mes)

    filtros = {
        "mes":    mes,
        "anio":   anio,
        "estado": estado,
    }

    if request.rrhh_movil:
        return responder({
            "pagina": pagina.number, "paginas": pagina.paginator.num_pages, "cantidad": cantidad_int,
            "meses": list(MESES_ESPANOL.items()), "anios": list(años),
            "autorizacionDocumental": settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA,
            "liquidaciones": [{
                "id": item.pk, "periodo": f"{item.nombre_mes} {item.año}",
                "firmada": bool(item.pdf_firmado), "fecha": fecha_movil(item.fecha_firma),
                "original": reverse("liquidaciones:ver_pdf", args=[item.pk]) if item.archivo_pdf_liquidacion else None,
                "archivo": reverse("liquidaciones:descargar_pdf", args=[item.pk]) if item.pdf_firmado else None,
                "firmar": reverse("liquidaciones:firmar_liquidacion", args=[item.pk])
                if item.archivo_pdf_liquidacion and not item.pdf_firmado else None,
            } for item in pagina],
        })

    return render(request, 'liquidaciones/listar.html', {
        "pagina":   pagina,
        "cantidad": str(cantidad_int),
        "filtros":  filtros,
        "meses":    MESES_ESPANOL.items(),
        "años":     años,
    })


@login_required
def ver_pdf_liquidacion(request, pk):
    usuario = request.user

    try:
        liquidacion = Liquidacion.objects.get(pk=pk, tecnico=usuario)
    except Liquidacion.DoesNotExist:
        messages.error(
            request, "La liquidación solicitada no existe o no te pertenece.")
        return redirect('liquidaciones:listar')

    archivo = liquidacion.archivo_pdf_liquidacion

    if archivo and archivo.name:
        try:
            nombre_pdf = Path(archivo.name).name
            if not nombre_pdf.lower().endswith(".pdf"):
                nombre_pdf += ".pdf"

            return FileResponse(
                archivo.open("rb"),
                content_type="application/pdf",
                as_attachment=False,
                filename=nombre_pdf,
            )
        except Exception as e:
            logger.error(f"[ver_pdf_liquidacion] Error al abrir PDF: {e}")
            messages.error(request, "No se pudo abrir el archivo PDF.")
            return redirect('liquidaciones:listar')
    else:
        messages.error(request, "El archivo ya no está disponible.")
        return redirect('liquidaciones:listar')


def _build_signature_rect(page, label_candidates, side='left'):
    """
    Busca el texto de la línea de firma (ej: 'FIRMA DEL EMPLEADOR')
    y construye un rectángulo justo encima de esa línea.

    side: 'left' o 'right' solo se usa para un fallback proporcional.
    """
    rect = None

    # Intentar cada variante de texto (por si cambia may/minúsculas)
    for text in label_candidates:
        hits = page.search_for(text)
        if hits:
            rect = hits[0]
            break

    page_rect = page.rect
    page_w = page_rect.width
    page_h = page_rect.height

    sig_height = 56          # alto de la firma
    margin_top = 10          # separación entre texto y firma
    extra_x = 20             # espacio lateral extra respecto al texto

    if rect:
        # Coordenadas basadas en la posición real del texto
        bottom = rect.y0 - margin_top          # un poco sobre la línea de texto
        top = bottom - sig_height              # más arriba todavía
        left = max(rect.x0 - extra_x, page_rect.x0)
        right = min(rect.x1 + extra_x, page_rect.x1)

        # Aseguramos que top < bottom
        if top < bottom:
            return fitz.Rect(left, top, right, bottom)

    # ---- Fallback si no se encontró el texto ----
    # Usamos posiciones proporcionales al tamaño de la página
    y_bottom = page_h * 0.87
    y_top = y_bottom - sig_height
    if side == 'left':
        x_left = page_w * 0.10
        x_right = page_w * 0.40
    else:  # 'right'
        x_left = page_w * 0.60
        x_right = page_w * 0.90

    return fitz.Rect(x_left, y_top, x_right, y_bottom)


def _recuadros_firma(pagina):
    return (
        _build_signature_rect(pagina, ["FIRMA DEL EMPLEADOR"], side="left"),
        _build_signature_rect(pagina, ["FIRMA DEL TRABAJADOR"], side="right"),
    )


def _tiene_marcas_de_firma(pagina, recuadros):
    for imagen in pagina.get_image_info():
        caja = fitz.Rect(imagen["bbox"])
        superficie = caja.get_area()
        # Ignora imágenes que cubren toda la página, como un escaneo.
        if superficie and any((caja & zona).get_area() >= superficie * 0.8 for zona in recuadros):
            return True
    return False


def _estampar_firma_trabajador(page, espacio, firma, *, huella_registrada=None):
    if huella_registrada is None:
        page.insert_image(espacio, stream=firma)
        return

    division = espacio.x0 + espacio.width * 0.65
    recuadro_firma = fitz.Rect(espacio.x0, espacio.y0, division - 3, espacio.y1)
    recuadro_huella = fitz.Rect(division + 3, espacio.y1 - 40, espacio.x1, espacio.y1 - 10)
    page.insert_image(recuadro_firma, stream=firma)
    page.insert_image(recuadro_huella, stream=huella_registrada)



TEXTO_FIRMA_LIQUIDACION = (
    "Declaro que revisé esta liquidación y confirmo que deseo firmar electrónicamente este ejemplar. "
    "Autorizo que la imagen de mi firma registrada se incorpore únicamente a este PDF al confirmar."
)
SELLO_FIRMA_LIQUIDACION = "rrhh-firma-liquidacion"
TEXTO_HUELLA_LIQUIDACION = (
    "El PDF final incluirá tu huella registrada junto a tu firma, según la autorización firmada. "
    "Si necesitas revocar esa autorización, contacta a RR. HH. antes de firmar."
)


@login_required
@autorizacion_movil
def firmar_liquidacion(request, pk):
    usuario = request.user
    liquidacion = get_object_or_404(Liquidacion, pk=pk, tecnico=usuario)
    firma_trazable = settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA
    identidad_documento = None
    contenido_original = None
    registro_huella = None
    if firma_trazable:
        if liquidacion.pdf_firmado:
            messages.info(request, "Esta liquidación ya tiene un ejemplar firmado.")
            return redirect("liquidaciones:listar")
        consentimiento = AutorizacionDocumentacionLaboral.objects.filter(trabajador=usuario).first()
        if not consentimiento or not consentimiento.habilita_entrega_electronica:
            messages.info(request, "Tu autorización electrónica debe contar con respaldo contractual validado por RR. HH.")
            return redirect("rrhh:autorizacion_documental")
        if not liquidacion.archivo_pdf_liquidacion:
            return HttpResponseBadRequest("No se encontró el PDF.")
        try:
            with liquidacion.archivo_pdf_liquidacion.open("rb") as archivo:
                contenido_original = archivo.read(MAX_BYTES_CORREO + 1)
        except Exception:
            return HttpResponseBadRequest("No se pudo abrir el PDF.")
        if len(contenido_original) > MAX_BYTES_CORREO:
            return HttpResponseBadRequest("El PDF supera los 15 MB del flujo de firma.")
        identidad_documento = {
            "liquidacion": pk, "trabajador": usuario.pk, "consentimiento": consentimiento.pk,
            "sha256": sha256(contenido_original).hexdigest(),
            "version_archivo": sha256(liquidacion.archivo_pdf_liquidacion.name.encode()).hexdigest(),
        }
        if settings.RRHH_REGISTRO_HUELLA_HABILITADO:
            registro_huella = RegistroHuellaLaboral.objects.filter(
                trabajador=usuario, revocado_en__isnull=True, vence_el__gte=timezone.localdate(),
            ).defer("imagen_cifrada").first()
            if registro_huella:
                identidad_documento["registro_huella"] = registro_huella.pk
        if request.method == "POST":
            try:
                confirmado = signing.loads(
                    request.POST.get("documento", ""), salt=SELLO_FIRMA_LIQUIDACION, max_age=1800,
                )
            except signing.BadSignature:
                confirmado = None
            if confirmado != identidad_documento or request.POST.get("confirmo_firma") != "on":
                messages.error(request, "Vuelve a revisar el PDF y confirma la firma del ejemplar actual.")
                return redirect("liquidaciones:firmar_liquidacion", pk=pk)

    if not usuario.firma_digital or not usuario.firma_digital.name:
        messages.warning(request, "Debes registrar tu firma digital primero.")
        return redirect('liquidaciones:registrar_firma')

    if request.rrhh_movil and request.method == "POST":
        if liquidacion.pdf_firmado:
            return responder({"message": "Esta liquidación ya tiene un ejemplar firmado."}, 409)
        if request.POST.get("confirmo_firma") != "on":
            return responder({"message": "Confirma que revisaste la liquidación."}, 400)

    if request.method == 'POST':
        etapa = 'leer PDF original'
        try:
            if not liquidacion.archivo_pdf_liquidacion or not liquidacion.archivo_pdf_liquidacion.name:
                return HttpResponseBadRequest("No se encontró el PDF.")

            # 1. Leer PDF original
            if contenido_original is None:
                with liquidacion.archivo_pdf_liquidacion.open("rb") as archivo:
                    contenido_original = archivo.read()
            original_pdf = BytesIO(contenido_original)

            etapa = "leer firma del trabajador"
            # 2. Firma del usuario
            with usuario.firma_digital.open('rb') as f:
                firma_usuario_io = BytesIO(f.read())

            etapa = "leer firma del representante legal"
            # 3. Firma del representante legal (desde modelo en Cloudinary)
            firma_representante = FirmaRepresentanteLegal.objects.order_by('-fecha_subida').first()
            if not firma_representante or not firma_representante.archivo:
                return HttpResponseBadRequest("No se encontró la firma del representante legal.")

            url_representante = firma_representante.archivo.url
            response = requests.get(url_representante, timeout=10)
            if response.status_code != 200:
                raise Exception("No se pudo descargar la firma del representante legal.")
            firma_representante_io = BytesIO(response.content)

            etapa = "preparar imágenes de firma"
            # 4. Convertir firmas a PNG
            img_usuario = Image.open(firma_usuario_io).convert("RGBA")
            img_representante = Image.open(firma_representante_io).convert("RGBA")

            output_usuario = BytesIO()
            img_usuario.save(output_usuario, format='PNG')
            output_usuario.seek(0)

            output_representante = BytesIO()
            img_representante.save(output_representante, format='PNG')
            output_representante.seek(0)

            etapa = "abrir PDF para aplicar firmas"
            # 5. Insertar firmas en PDF (última página)
            doc = fitz.open(stream=original_pdf, filetype='pdf')
            page = doc[-1]

            rect_empleador, rect_trabajador = _recuadros_firma(page)
            if _tiene_marcas_de_firma(page, (rect_empleador, rect_trabajador)):
                doc.close()
                messages.error(request, "El PDF ya tiene marcas en la zona de firma. Pide a RR. HH. el ejemplar original sin firmar.")
                return redirect("liquidaciones:listar")

            etapa = "consultar huella del representante legal"
            registro_representante = None
            representante_id = firma_representante.representante_id
            if firma_trazable and settings.RRHH_REGISTRO_HUELLA_HABILITADO and representante_id:
                registro_representante = RegistroHuellaLaboral.objects.filter(
                    trabajador_id=representante_id, revocado_en__isnull=True,
                    vence_el__gte=timezone.localdate(),
                ).first()

            etapa = "aplicar firmas y huellas al PDF"
            for espacio, firma, registro in (
                (rect_empleador, output_representante, registro_representante),
                (rect_trabajador, output_usuario, registro_huella),
            ):
                huella = None
                if registro:
                    try:
                        huella = leer_huella_laboral(registro)
                    except ValidationError:
                        messages.error(request, "La captura de huella no es legible. RR. HH. debe reemplazarla antes de firmar.")
                        return redirect("liquidaciones:firmar_liquidacion", pk=pk)
                _estampar_firma_trabajador(page, espacio, firma, huella_registrada=huella)

            etapa = "generar PDF firmado"
            # 6. Guardar PDF firmado
            pdf_firmado_io = BytesIO()
            doc.save(pdf_firmado_io, deflate=True)
            doc.close()
            pdf_firmado_io.seek(0)

            nombre_base = Path(liquidacion.archivo_pdf_liquidacion.name).name
            content = ContentFile(pdf_firmado_io.read())
            if firma_trazable:
                etapa = "reservar liquidación para guardar la firma"
                with transaction.atomic():
                    liquidaciones = Liquidacion.objects.filter(pk=pk, tecnico=usuario)
                    if connection.vendor == "sqlite":
                        # SQLite ignora select_for_update. Adquiere el bloqueo de escritura
                        # antes de leer, para evitar un fallo al escribir si otra petición se adelantó.
                        liquidaciones.update(firmada=F("firmada"))
                    actual = liquidaciones.select_for_update().get()
                    if actual.pdf_firmado or actual.archivo_pdf_liquidacion.name != liquidacion.archivo_pdf_liquidacion.name:
                        messages.error(request, "La liquidación cambió. Vuelve a revisar el ejemplar vigente.")
                        return redirect("liquidaciones:listar")
                    declaracion = TEXTO_FIRMA_LIQUIDACION
                    if registro_huella:
                        RegistroHuellaLaboral.objects.select_for_update().get(
                            pk=registro_huella.pk, trabajador=usuario, revocado_en__isnull=True,
                            vence_el__gte=timezone.localdate(),
                        )
                        declaracion += (
                            f" Se incorporó la huella registrada en el registro {registro_huella.pk}, "
                            f"con autorización firmada en el ejemplar {registro_huella.respaldo_id}."
                        )
                    if registro_representante:
                        RegistroHuellaLaboral.objects.select_for_update().get(
                            pk=registro_representante.pk, trabajador_id=representante_id,
                            revocado_en__isnull=True, vence_el__gte=timezone.localdate(),
                        )
                        declaracion += (
                            f" Se incorporó la huella del representante legal del registro "
                            f"{registro_representante.pk}, con autorización en el ejemplar "
                            f"{registro_representante.respaldo_id}."
                        )
                    etapa = "archivar ejemplar firmado"
                    entrega = registrar_ejemplar(
                        trabajador=usuario, responsable=usuario, origen=f"liquidacion:{pk}",
                        titulo="Liquidación de remuneraciones", archivo=content,
                        sha256_documento_suscrito=identidad_documento["sha256"],
                        declaracion_firma=declaracion,
                        consentimiento_requerido=identidad_documento["consentimiento"],
                    )
                    content.seek(0)
                    etapa = "guardar copia firmada"
                    actual.pdf_firmado.save(nombre_base, content, save=False)
                    actual.firmada = True
                    actual.fecha_firma = now()
                    actual.save(update_fields=["pdf_firmado", "firmada", "fecha_firma"])
                    transaction.on_commit(lambda: programar_envio_liquidacion(entrega.pk), robust=True)
            else:
                liquidacion.pdf_firmado.save(nombre_base, content, save=False)
                liquidacion.firmada = True
                liquidacion.fecha_firma = now()
                liquidacion.save()

            if firma_trazable:
                messages.success(request, "Liquidación firmada. Ya puedes descargar el PDF. La copia por correo se enviará en segundo plano.")
            else:
                messages.success(request, "Liquidación firmada correctamente.")
            return redirect('liquidaciones:listar')

        except Exception as e:
            if firma_trazable:
                logger.warning(
                    "No se pudo completar la firma de la liquidación %s. Etapa: %s. Error: %s. Código SQLite: %s.",
                    pk, etapa, type(e).__name__, getattr(e.__cause__, "sqlite_errorname", None),
                )
                if isinstance(e, OperationalError) and getattr(e.__cause__, "sqlite_errorcode", 0) & 0xff in {5, 6}:
                    messages.error(request, "El sistema está ocupado. Vuelve a intentar firmar la liquidación.")
                    return redirect("liquidaciones:firmar_liquidacion", pk=pk)
                messages.error(request, "No se pudo guardar la firma. Vuelve a intentarlo o contacta a RR. HH.")
                return redirect("liquidaciones:firmar_liquidacion", pk=pk)
            logger.error(f"[firmar_liquidacion] Error: {e}")
            return HttpResponseBadRequest(f"Error al firmar: {e}")

    if request.rrhh_movil:
        return responder({
            "texto": TEXTO_FIRMA_LIQUIDACION,
            "textoHuella": TEXTO_HUELLA_LIQUIDACION if registro_huella else "",
            "documento": signing.dumps(identidad_documento, salt=SELLO_FIRMA_LIQUIDACION) if firma_trazable else "",
            "original": reverse("liquidaciones:ver_pdf", args=[pk]),
            "firma": usuario.firma_digital.url,
        })

    return render(request, 'liquidaciones/firmar.html', {
        'liquidacion': liquidacion,
        'tecnico': usuario,
        'solo_lectura': True,
        'firmar_documento': True,
        'texto_firma': TEXTO_FIRMA_LIQUIDACION,
        'texto_huella': TEXTO_HUELLA_LIQUIDACION if registro_huella else "",
        'documento_firma': signing.dumps(identidad_documento, salt=SELLO_FIRMA_LIQUIDACION) if firma_trazable else "",
    })

@login_required
def registrar_firma(request):
    usuario = request.user
    try:
        redireccion = request.GET.get(
            'next') or reverse('liquidaciones:listar')
    except NoReverseMatch:
        redireccion = '/'  # Fallback seguro si algo falla

    # Eliminar firma
    if request.method == 'POST' and 'eliminar_firma' in request.POST:
        if usuario.firma_digital:
            usuario.firma_digital.delete(save=True)
            messages.success(request, "Firma digital eliminada correctamente.")
        else:
            messages.info(request, "No había firma registrada para eliminar.")
        return redirect(request.path)

    # Guardar firma
    if request.method == 'POST' and 'firma_digital' in request.POST:
        data_url = request.POST.get('firma_digital')

        try:
            content = ContentFile(decodificar_firma_png(data_url))

            nombre_archivo = f"firmas/usuario_{usuario.id}_firma.png"

            # Eliminar anterior si existe
            if usuario.firma_digital and usuario.firma_digital.storage.exists(usuario.firma_digital.name):
                usuario.firma_digital.delete(save=False)

            usuario.firma_digital.save(nombre_archivo, content, save=True)

            messages.success(
                request, "Tu firma digital ha sido guardada correctamente.")
            return redirect(redireccion)

        except ValidationError as error:
            messages.error(request, error.message)
            return redirect(request.get_full_path())
        except Exception as e:
            messages.error(
                request,
                f"Error al guardar la firma. Verifica que sea una imagen PNG válida. Detalles: {e}"
            )
            return redirect(request.path)

    # Determinar base html según si es admin
    base_template = 'dashboard_admin/base.html' if usuario.is_staff else 'dashboard/base.html'

    return render(request, 'liquidaciones/registrar_firma.html', {
        'tecnico': usuario,
        'base_template': base_template
    })


@login_required
def liquidaciones_pdf(request):
    usuario = request.user
    liquidaciones = Liquidacion.objects.filter(tecnico=usuario)

    html_string = render_to_string('liquidaciones/liquidaciones_pdf.html', {
        'liquidaciones': liquidaciones,
        # si tu template usa {{ tecnico }}, esto se mantiene
        'tecnico': usuario,
    })

    response = HttpResponse(content_type='application/pdf')
    response['Content-Disposition'] = 'inline; filename="liquidaciones.pdf"'

    HTML(string=html_string, base_url=request.build_absolute_uri()).write_pdf(response)
    return response


@login_required
def descargar_pdf(request, pk):
    usuario = request.user
    print("en descargar")
    try:
        liquidacion = Liquidacion.objects.get(pk=pk, tecnico=usuario)
    except Liquidacion.DoesNotExist:
        messages.error(request, "La liquidación no existe o no te pertenece.")
        return redirect('liquidaciones:listar')

    archivo = liquidacion.pdf_firmado
    # archivo = liquidacion.archivo_pdf_liquidacion
    print(archivo)
    if archivo and archivo.name:

        try:
            apellido = liquidacion.tecnico.last_name or "tecnico"
            año = liquidacion.año
            mes = f"{liquidacion.mes:02d}"  # formato 01, 02, ..., 12
            nombre_archivo = f"liquidacion_{apellido}_{año}_{mes}.pdf"
            # return FileResponse(archivo.open('rb'), content_type='application/pdf')
            return FileResponse(
                archivo.open('rb'),
                content_type='application/pdf',
                as_attachment=True,
                filename=nombre_archivo
            )
        except Exception as e:
            print("ERROR: ", e)
            logger.error(
                f"[descargar_pdf] Error al abrir archivo firmado: {e}")
            messages.error(request, "No se pudo abrir el archivo firmado.")
            return redirect('liquidaciones:listar')
    else:
        messages.error(request, "El archivo firmado ya no está disponible.")
        return redirect('liquidaciones:listar')


@login_required
def confirmar_firma(request, pk):
    if settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA:
        return redirect("liquidaciones:firmar_liquidacion", pk=pk)
    user = request.user

    if user.is_staff:
        messages.error(
            request, "Solo los técnicos pueden confirmar una firma.")
        return redirect('liquidaciones:listar')

    liquidacion = get_object_or_404(Liquidacion, pk=pk, tecnico=user)

    if not liquidacion.firmada:
        liquidacion.firmada = True
        liquidacion.fecha_firma = timezone.now()
        liquidacion.save()
        logger.info(
            f"[confirmar_firma] Liquidación {pk} firmada por el técnico {user.pk}")
        messages.success(request, "Firma confirmada correctamente.")
    else:
        logger.info(
            f"[confirmar_firma] Liquidación {pk} ya estaba firmada por el técnico {user.pk}")
        messages.info(request, "La liquidación ya estaba firmada.")

    return redirect('liquidaciones:listar')


@staff_member_required
@csrf_protect
def confirmar_reemplazo(request):
    if request.method == 'POST':
        if '_reemplazar' in request.POST:
            data = request.session.get('duplicado_data')
            archivo_binario = request.session.get('archivo_temporal_bytes')
            archivo_nombre = request.session.get('archivo_temporal_nombre')

            if data and archivo_binario and archivo_nombre:
                tecnico_id = data.get('tecnico')
                mes = data.get('mes')
                año = data.get('año')

                anterior = Liquidacion.objects.filter(
                    tecnico_id=tecnico_id, mes=mes, año=año
                ).first()

                if anterior:
                    if _liquidacion_protegida(anterior):
                        messages.error(request, "La liquidación tiene firma o historial. Usa Rectificar para conservar sus ejemplares.")
                        return redirect("liquidaciones:admin_lista")
                    # Intentar eliminar archivos sin usar storage.exists()
                    try:
                        if anterior.pdf_firmado:
                            anterior.pdf_firmado.delete(save=False)
                    except Exception as e:
                        logger.warning(
                            f"[confirmar_reemplazo] No se pudo eliminar pdf_firmado: {e}")

                    try:
                        if anterior.archivo_pdf_liquidacion:
                            anterior.archivo_pdf_liquidacion.delete(save=False)
                    except Exception as e:
                        logger.warning(
                            f"[confirmar_reemplazo] No se pudo eliminar archivo_pdf_liquidacion: {e}")

                    anterior.delete()

                # Guardar nuevo archivo en Cloudinary
                nombre_final = f"liquidaciones_sin_firmar/{uuid.uuid4()}_{archivo_nombre}"
                ruta_guardada = default_storage.save(
                    nombre_final, ContentFile(archivo_binario))

                nueva = Liquidacion(
                    tecnico_id=tecnico_id,
                    mes=mes,
                    año=año,
                    firmada=False
                )
                nueva.archivo_pdf_liquidacion.name = ruta_guardada
                nueva.save()

                messages.success(
                    request, "✅ Liquidación reemplazada correctamente.")

                # Limpiar sesión
                request.session.pop('duplicado_data', None)
                request.session.pop('archivo_temporal_bytes', None)
                request.session.pop('archivo_temporal_nombre', None)

                return redirect('admin:liquidaciones_liquidacion_changelist')

        elif '_cancelar' in request.POST:
            request.session.pop('duplicado_data', None)
            request.session.pop('archivo_temporal_bytes', None)
            request.session.pop('archivo_temporal_nombre', None)

            messages.info(
                request, "❌ Se canceló el reemplazo de la liquidación.")
            return redirect('admin:liquidaciones_liquidacion_changelist')

    # GET
    data = request.session.get('duplicado_data', {})
    archivo_nombre = request.session.get('archivo_temporal_nombre', '')

    tecnico_nombre = ''
    if data.get('tecnico'):
        obj = Liquidacion.objects.filter(tecnico_id=data['tecnico']).first()
        tecnico_nombre = obj.tecnico if obj else ''

    return render(request, 'liquidaciones/confirmar_reemplazo.html', {
        'tecnico_id': data.get('tecnico'),
        'tecnico': tecnico_nombre,
        'mes': data.get('mes'),
        'año': data.get('año'),
        'pdf_name': archivo_nombre,
    })


MESES_ESPANOL = {
    1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril",
    5: "Mayo", 6: "Junio", 7: "Julio", 8: "Agosto",
    9: "Septiembre", 10: "Octubre", 11: "Noviembre", 12: "Diciembre"
}


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def carga_masiva_liquidaciones(request):
    """
    Flujo en dos pasos:

    1) POST con archivos -> genera PREVIEW (no guarda nada) y guarda datos en sesión.
       - Detecta mes/año desde el PDF por cada página.
       - Marca duplicados (ya existe liquidación para técnico+mes+año).

    2) POST con confirmar=1 -> crea/actualiza las Liquidaciones usando lo de la sesión.
       - modo = "solo_nuevas" => no reemplaza duplicados.
       - modo = "reemplazar"  => reemplaza también duplicados.
    """
    User = get_user_model()

    form = CargaMasivaLiquidacionesForm()
    resumen = None
    asociadas = []
    no_asociadas = []
    lote = None

    # --------- Paso 2: Confirmar carga real ---------
    if request.method == 'POST' and request.POST.get("confirmar") == "1":
        preview = request.session.get("carga_liq_preview")

        if not preview or request.POST.get("lote") != preview.get("lote"):
            messages.error(request, "No hay una carga previa para confirmar.")
            return redirect('liquidaciones:carga_masiva')

        total_archivos = preview["total_archivos"]
        total_paginas = preview["total_paginas"]
        duplicados = preview.get("duplicados", 0)
        modo = request.POST.get("modo")
        if modo not in ("solo_nuevas", "reemplazar"):
            return HttpResponseBadRequest("Selecciona un modo de carga.")
        confirmar_rectificaciones = request.POST.get("rectificar_protegidas") == "1"

        asociadas_preview = preview["asociadas"]
        no_asociadas_preview = preview["no_asociadas"]

        # partimos de las no asociadas de la preview
        no_asociadas = list(no_asociadas_preview)

        for item in asociadas_preview:
            usuario_id = item["usuario_id"]
            mes = item["mes"]
            año = item["año"]
            ya_existe = item.get("ya_existe", False)

            try:
                usuario = User.objects.get(pk=usuario_id)
            except User.DoesNotExist:
                item_error = {
                    "archivo": item["archivo"],
                    "pagina": item["pagina"],
                    "rut": item["rut"],
                    "nombre": item["nombre"],
                    "mes": mes,
                    "año": año,
                    "motivo": "El usuario ya no existe.",
                }
                no_asociadas.append(item_error)
                continue

            try:
                liquidacion, creada, rectificada = _guardar_liquidacion_masiva(
                    item, usuario, request.user, modo, confirmar_rectificaciones,
                )
            except ValueError as exc:
                no_asociadas.append({**item, "motivo": str(exc)})
                continue
            except Exception:
                logger.exception("No se pudo cargar la liquidación de la página %s.", item["pagina"])
                no_asociadas.append({**item, "motivo": "No se pudo guardar esta liquidación."})
                continue

            asociadas.append({
                "archivo": item["archivo"],
                "pagina": item["pagina"],
                "rut": item["rut"],
                "nombre": item["nombre"],
                "usuario": usuario,
                "mes": mes,
                "año": año,
                "ya_existe": ya_existe,
                "liquidacion": liquidacion,
                "creada": creada,
                "rectificada": rectificada,
            })

        # limpiar sesión
        try:
            del request.session["carga_liq_preview"]
        except KeyError:
            pass

        resumen = {
            "total_archivos": total_archivos,
            "total_paginas": total_paginas,
            "total_asociadas": len(asociadas),
            "total_no_asociadas": len(no_asociadas),
            "duplicados": duplicados,
            "confirmado": True,
        }

        messages.success(request, "Las liquidaciones se cargaron correctamente.")

        form = CargaMasivaLiquidacionesForm()

        return render(
            request,
            "liquidaciones/carga_masiva_liquidaciones.html",
            {
                "form": form,
                "resumen": resumen,
                "asociadas": asociadas,
                "no_asociadas": no_asociadas,
            },
        )

    # --------- Paso 1: Preview ---------
    if request.method == 'POST' and request.POST.get("confirmar") != "1":
        form = CargaMasivaLiquidacionesForm(request.POST)

        # 🔹 Archivos directamente desde request.FILES
        archivos = request.FILES.getlist('archivos')

        # Validación manual de archivos
        if not archivos:
            form.add_error(None, "Debes subir al menos un archivo PDF.")
        else:
            for archivo in archivos:
                nombre = archivo.name
                content_type = (archivo.content_type or "").lower()
                if not nombre.lower().endswith('.pdf') or content_type not in ("application/pdf", "application/x-pdf"):
                    form.add_error(
                        None,
                        f"El archivo '{nombre}' no es un PDF válido."
                    )
                    break

        if form.is_valid():
            # mapa de usuarios por clave de RUT
            usuarios = User.objects.exclude(identidad__isnull=True).exclude(identidad__exact="")
            usuarios_por_rut = {}
            for u in usuarios:
                clave = rut_clave(u.identidad)
                if clave:
                    usuarios_por_rut.setdefault(clave, u)

            total_archivos = len(archivos)
            total_paginas = 0
            duplicados = 0

            asociadas = []
            no_asociadas = []

            asociadas_session = []
            no_asociadas_session = []

            # cache de liquidaciones existentes para no consultar mil veces
            existentes_cache = {}

            for archivo in archivos:
                resultados = extraer_paginas_liquidaciones(archivo)

                for item in resultados:
                    total_paginas += 1

                    mes = item.get("mes")
                    anio = item.get("anio")

                    # Error al leer o sin RUT
                    if not item["ok"] or not item["rut"]:
                        fila = {
                            "archivo": archivo.name,
                            "pagina": item["pagina"],
                            "rut": item["rut"],
                            "nombre": item["nombre"],
                            "mes": mes,
                            "año": anio,
                            "motivo": item["motivo"] or "Error al leer la página.",
                        }
                        no_asociadas.append(fila)
                        no_asociadas_session.append(fila)
                        continue

                    # Sin mes/año detectado
                    if not mes or not anio:
                        fila = {
                            "archivo": archivo.name,
                            "pagina": item["pagina"],
                            "rut": item["rut"],
                            "nombre": item["nombre"],
                            "mes": mes,
                            "año": anio,
                            "motivo": "No se pudo detectar mes y año en la página.",
                        }
                        no_asociadas.append(fila)
                        no_asociadas_session.append(fila)
                        continue

                    rut = item["rut"]
                    nombre = item["nombre"]
                    clave_pdf = rut_clave(rut)

                    usuario = usuarios_por_rut.get(clave_pdf)

                    if not usuario:
                        fila = {
                            "archivo": archivo.name,
                            "pagina": item["pagina"],
                            "rut": rut,
                            "nombre": nombre,
                            "mes": mes,
                            "año": anio,
                            "motivo": "No existe un usuario con este RUT (identidad).",
                        }
                        no_asociadas.append(fila)
                        no_asociadas_session.append(fila)
                        continue

                    # Ver si ya existe liquidación para este técnico+mes+año
                    clave_existente = (usuario.id, anio, mes)
                    existente = existentes_cache.get(clave_existente)
                    if existente is None:
                        existente = Liquidacion.objects.filter(
                            tecnico=usuario, año=anio, mes=mes
                        ).first()
                        existentes_cache[clave_existente] = existente

                    ya_existe = existente is not None
                    protegida = ya_existe and _liquidacion_protegida(existente)
                    if ya_existe:
                        duplicados += 1

                    # índice dentro del listado de asociadas de la sesión
                    preview_index = len(asociadas_session)

                    # Para mostrar en el preview (todavía sin liquidación)
                    asociadas.append({
                        "archivo": archivo.name,
                        "pagina": item["pagina"],
                        "rut": rut,
                        "nombre": nombre,
                        "usuario": usuario,
                        "mes": mes,
                        "año": anio,
                        "ya_existe": ya_existe,
                        "protegida": protegida,
                        "firmada": ya_existe and bool(existente.pdf_firmado or existente.firmada),
                        "nombre_mes": MESES_ESPANOL.get(mes, mes),
                        "liquidacion": None,      # se llenará en el paso 2
                        "preview_index": preview_index,  # para ver el PDF
                    })

                    # Para guardar en sesión (datos necesarios para guardar luego)
                    filename = f"{rut.replace('-', '')}-liquidacion-{anio}-{mes}.pdf"
                    pdf_b64 = base64.b64encode(item["pdf_bytes"]).decode("ascii")

                    asociadas_session.append({
                        "archivo": archivo.name,
                        "pagina": item["pagina"],
                        "rut": rut,
                        "nombre": nombre,
                        "usuario_id": usuario.id,
                        "mes": mes,
                        "año": anio,
                        "ya_existe": ya_existe,
                        "protegida": protegida,
                        "existente_id": existente.pk if existente else None,
                        "version": _identidad_rectificacion(existente) if existente else None,
                        "filename": filename,
                        "pdf_base64": pdf_b64,
                    })

            resumen = {
                "total_archivos": total_archivos,
                "total_paginas": total_paginas,
                "total_asociadas": len(asociadas),
                "total_no_asociadas": len(no_asociadas),
                "duplicados": duplicados,
                "confirmado": False,
            }

            lote = uuid.uuid4().hex
            request.session["carga_liq_preview"] = {
                "lote": lote,
                "total_archivos": total_archivos,
                "total_paginas": total_paginas,
                "duplicados": duplicados,
                "asociadas": asociadas_session,
                "no_asociadas": no_asociadas_session,
            }

            messages.info(
                request,
                "Revisa el resumen. Si estás conforme, presiona 'Cargar' para guardar las liquidaciones."
            )
        else:
            messages.error(request, "Revisa el formulario, hay errores en los datos enviados.")

    contexto = {
        "form": form,
        "lote": lote,
        "protegidas": [item for item in asociadas if item["protegida"]],
        "resumen": resumen,
        "asociadas": asociadas,
        "no_asociadas": no_asociadas,
    }
    return render(request, "liquidaciones/carga_masiva_liquidaciones.html", contexto)


@staff_member_required
@rol_requerido('admin', 'pm', 'rrhh')
def preview_pdf_carga_masiva(request, index: int):
    """
    Devuelve el PDF de una página de liquidación que está en el preview
    (almacenado en request.session["carga_liq_preview"]).
    """
    preview = request.session.get("carga_liq_preview")
    if not preview:
        raise Http404("No hay una carga masiva en sesión.")

    try:
        index = int(index)
        item = preview["asociadas"][index]
    except (ValueError, KeyError, IndexError, TypeError):
        raise Http404("PDF de preview no encontrado.")

    pdf_bytes = base64.b64decode(item["pdf_base64"])
    filename = item.get("filename", "liquidacion.pdf")

    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{filename}"'
    return response




@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def crear_liquidacion(request):

    if request.method == 'POST':
        form = LiquidacionForm(request.POST, request.FILES)
        if form.is_valid():
            # fields=(tecnico;mes;año;monto;archivo_pdf_liquidacion;pdf_firmado;fecha_firma;firmada)
            liquidacion = form.save()

            crear_notificacion(
                usuario=liquidacion.tecnico,
                mensaje="Tienes una nueva liquidación pendiente por firmar.",
                # Ajusta si tu URL se llama diferente
                url=reverse('liquidaciones:listar'),
                tipo='info'
            )

            messages.success(request, "Liquidación creada con éxito.")
            # return redirect('liquidaciones:lista_liquidaciones')
            return redirect('liquidaciones:admin_lista')
    else:
        hoy = timezone.localdate()
        form = LiquidacionForm(initial={"mes": hoy.month, "año": hoy.year})

    existente = None
    if form.is_bound and form.non_field_errors():
        datos = form.cleaned_data
        existente = Liquidacion.objects.filter(
            tecnico=datos.get("tecnico"), mes=datos.get("mes"), año=datos.get("año"),
        ).first()
    return render(request, 'liquidaciones/crear_liquidacion.html', {'form': form, 'existente': existente})


@method_decorator(login_required, name='dispatch')
class UsuarioAutocomplete(AutoResponseView):
    def get_queryset(self):
        qs = User.objects.filter(is_active=True)
        if self.q:
            qs = qs.filter(
                Q(identidad__icontains=self.q) |
                Q(first_name__icontains=self.q) |
                Q(last_name__icontains=self.q)
            )
        return qs

    def get_result_label(self, item):
        return f"{item.identidad} - {item.first_name} {item.last_name}"

    def get_result_value(self, item):
        return str(item.pk)


def _liquidacion_protegida(liquidacion):
    return bool(liquidacion.pdf_firmado or liquidacion.firmada or liquidacion.rectificaciones.exists()
                or EntregaDocumentacionLaboral.objects.filter(
                    trabajador_id=liquidacion.tecnico_id, origen=f"liquidacion:{liquidacion.pk}",
                ).exists())


def _identidad_rectificacion(liquidacion):
    return sha256(repr((
        liquidacion.archivo_pdf_liquidacion.name, liquidacion.pdf_firmado.name, liquidacion.fecha_firma,
    )).encode()).hexdigest()


def _guardar_liquidacion_masiva(item, usuario, responsable, modo, confirmar_rectificaciones):
    pdf = ContentFile(base64.b64decode(item["pdf_base64"]), name=item["filename"])
    archivo = None
    nombre_anterior = None
    try:
        with transaction.atomic():
            filas = Liquidacion.objects.filter(tecnico=usuario, mes=item["mes"], año=item["año"])
            if connection.vendor == "sqlite":
                filas.update(firmada=F("firmada"))
            vigente = filas.select_for_update().first()
            if vigente and modo == "solo_nuevas":
                raise ValueError("Ya existía una liquidación para este trabajador y período. Se conservó la anterior.")

            protegida = vigente is not None and _liquidacion_protegida(vigente)
            if (
                (vigente.pk if vigente else None) != item["existente_id"]
                or (vigente and _identidad_rectificacion(vigente) != item["version"])
                or protegida != item["protegida"]
            ):
                raise ValueError("La liquidación cambió después de la vista previa. Vuelve a revisar el PDF en una nueva carga.")

            if protegida:
                if not confirmar_rectificaciones:
                    raise ValueError("Se conservó la liquidación con firma o historial.")
                validacion = RectificarLiquidacionForm(
                    {"version": item["version"], "motivo": "Reemplazo confirmado en carga masiva."},
                    {"archivo": pdf},
                )
                if not validacion.is_valid():
                    raise ValueError(" ".join(validacion.errors["archivo"]))
                with fitz.open(stream=pdf.read(), filetype="pdf") as documento:
                    pagina = documento[-1]
                    if _tiene_marcas_de_firma(pagina, _recuadros_firma(pagina)):
                        raise ValueError("El PDF ya tiene imágenes en la zona de firma. Adjunta el original sin firmas ni huellas.")
                pdf.seek(0)
                archivo = vigente.archivo_pdf_liquidacion
                nombre_anterior = archivo.name
                _guardar_rectificacion(vigente, filas, archivo, pdf, responsable, validacion.cleaned_data["motivo"])
                vigente.refresh_from_db()
                return vigente, False, True

            liquidacion, creada = Liquidacion.objects.update_or_create(
                tecnico=usuario, mes=item["mes"], año=item["año"],
                defaults={"archivo_pdf_liquidacion": pdf, "pdf_firmado": None,
                          "firmada": False, "fecha_firma": None},
            )
            nombre_mes = MESES_ESPANOL.get(int(item["mes"]), "Mes inválido")
            crear_notificacion(
                usuario=usuario, tipo="info", url=reverse("liquidaciones:listar"),
                mensaje=f"Se ha cargado una nueva liquidación correspondiente a {nombre_mes} de {item['año']}.",
            )
            return liquidacion, creada, False
    except Exception:
        if archivo and archivo._committed and archivo.name != nombre_anterior:
            try:
                archivo.delete(save=False)
            except Exception:
                logger.warning("No se pudo retirar el PDF temporal de la carga masiva.")
        raise


def _guardar_rectificacion(vigente, filas, archivo, pdf, responsable, motivo):
    RectificacionLiquidacion.objects.create(
        liquidacion=vigente, responsable=responsable, motivo=motivo,
        pdf_original=vigente.archivo_pdf_liquidacion.name or "",
        pdf_firmado=vigente.pdf_firmado.name or "", fecha_firma=vigente.fecha_firma,
    )
    archivo.save(f"rectificada-{uuid.uuid4().hex}.pdf", pdf, save=False)
    # El guardado habitual elimina los archivos reemplazados. Aquí quedan en el historial.
    filas.update(archivo_pdf_liquidacion=archivo.name, pdf_firmado=None, fecha_firma=None, firmada=False)
    from usuarios.push import programar
    programar("liquidacion", [vigente.tecnico_id], vigente.pk, filas.db)
    crear_notificacion(
        usuario=vigente.tecnico, tipo="info", url=reverse("liquidaciones:listar"),
        mensaje="Tienes una liquidación corregida disponible para revisar y firmar.",
    )


@login_required
@rol_requerido(*ROLES_RECTIFICAR_LIQUIDACION)
def rectificar_liquidacion(request, pk):
    liquidacion = get_object_or_404(Liquidacion.objects.select_related("tecnico"), pk=pk)
    form = RectificarLiquidacionForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        initial={"version": _identidad_rectificacion(liquidacion)},
    )
    if request.method == "POST" and form.is_valid():
        corregido = form.cleaned_data["archivo"]
        with fitz.open(stream=corregido.read(), filetype="pdf") as documento:
            pagina = documento[-1]
            if _tiene_marcas_de_firma(pagina, _recuadros_firma(pagina)):
                form.add_error("archivo", "Este PDF ya tiene imágenes en la zona de firma. Adjunta el original sin firmas ni huellas.")
        corregido.seek(0)

    if request.method == "POST" and form.is_valid():
        archivo = None
        try:
            with transaction.atomic():
                filas = Liquidacion.objects.filter(pk=pk)
                if connection.vendor == "sqlite":
                    filas.update(firmada=F("firmada"))
                vigente = filas.select_for_update().get()
                if form.cleaned_data["version"] != _identidad_rectificacion(vigente):
                    messages.error(request, "La liquidación cambió. Revisa la versión actual antes de rectificar.")
                    return redirect("liquidaciones:rectificar", pk=pk)

                archivo = vigente.archivo_pdf_liquidacion
                _guardar_rectificacion(vigente, filas, archivo, form.cleaned_data["archivo"],
                                        request.user, form.cleaned_data["motivo"])
        except Exception:
            if archivo and archivo._committed and archivo.name != liquidacion.archivo_pdf_liquidacion.name:
                try:
                    archivo.delete(save=False)
                except Exception:
                    logger.warning("No se pudo retirar el archivo temporal de la rectificación %s.", pk)
            logger.exception("No se pudo rectificar la liquidación %s.", pk)
            form.add_error(None, "No se pudo guardar la rectificación. Intenta nuevamente.")
        else:
            messages.success(request, "Liquidación rectificada. El nuevo ejemplar está disponible para el trabajador.")
            return redirect("liquidaciones:admin_lista")
    return render(request, "liquidaciones/rectificar.html", {"form": form, "liquidacion": liquidacion})


@login_required
@rol_requerido("admin", "rrhh")
def descargar_rectificacion(request, pk, tipo):
    rectificacion = get_object_or_404(RectificacionLiquidacion, pk=pk)
    archivo = {"original": rectificacion.pdf_original, "firmado": rectificacion.pdf_firmado}.get(tipo)
    if not archivo:
        raise Http404
    respuesta = FileResponse(archivo.open("rb"), as_attachment=True, filename=f"liquidacion-anterior-{tipo}.pdf")
    respuesta["Cache-Control"] = "private, no-store"
    return respuesta


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def eliminar_liquidacion(request, pk):
    liquidacion = get_object_or_404(Liquidacion, pk=pk)

    if request.method == "POST":
        if _liquidacion_protegida(liquidacion):
            messages.error(request, "La liquidación tiene firma o historial. Usa Rectificar para conservar sus ejemplares.")
            return redirect("liquidaciones:admin_lista")
        liquidacion.delete()
        messages.success(request, "Liquidación eliminada correctamente.")
        return redirect("liquidaciones:admin_lista")

    return render(request, "liquidaciones/eliminar_confirmacion.html", {"liquidacion": liquidacion})


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def editar_liquidacion(request, pk):
    liquidacion = get_object_or_404(Liquidacion, pk=pk)
    if _liquidacion_protegida(liquidacion):
        messages.error(request, "La liquidación tiene firma o historial. Usa Rectificar para conservar sus ejemplares.")
        return redirect("liquidaciones:admin_lista")
    antigua_ruta_pdf = (
        liquidacion.archivo_pdf_liquidacion.name if liquidacion.archivo_pdf_liquidacion else None
    )

    if request.method == 'POST':
        form = LiquidacionForm(
            request.POST, request.FILES, instance=liquidacion)
        if form.is_valid():
            nueva_ruta_pdf = request.FILES.get('archivo_pdf_liquidacion')

            # 🧠 Si se reemplaza el archivo, eliminamos la firma anterior
            if nueva_ruta_pdf and nueva_ruta_pdf.name != antigua_ruta_pdf:
                if liquidacion.pdf_firmado and default_storage.exists(liquidacion.pdf_firmado.name):
                    default_storage.delete(liquidacion.pdf_firmado.name)
                    messages.info(
                        request, "La firma anterior fue eliminada porque se reemplazó la liquidación.")

                liquidacion.pdf_firmado = None
                liquidacion.fecha_firma = None
                liquidacion.firmada = False

            form.save()
            messages.success(
                request, '✅ Liquidación actualizada correctamente.')
            return redirect('liquidaciones:admin_lista')
        else:
            messages.error(
                request, '❌ Hubo errores al actualizar la liquidación. Revisa los campos.')
    else:
        form = LiquidacionForm(instance=liquidacion)

    for nombre in ("archivo_pdf_liquidacion", "pdf_firmado"):
        form.fields[nombre].widget.template_name = "liquidaciones/_archivo_edicion.html"

    return render(request, 'liquidaciones/editar_liquidacion.html', {
        'form': form,
        'liquidacion': liquidacion,
    })


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def ver_pdf_firmado_admin(request, pk):
    try:
        liquidacion = Liquidacion.objects.get(pk=pk)
    except Liquidacion.DoesNotExist:
        messages.error(request, 'La liquidación no existe.')
        return redirect('liquidaciones:admin_lista')
    archivo = liquidacion.pdf_firmado
    if archivo and archivo.name:
        try:
            apellido = liquidacion.tecnico.last_name or 'tecnico'
            año = liquidacion.año
            mes = f'{liquidacion.mes:02d}'
            nombre_archivo = f'liquidacion_{apellido}_{año}_{mes}.pdf'
            _archivo_pdf = archivo.open('rb')
            return FileResponse(_archivo_pdf, content_type='application/pdf', filename=_nombre_pdf_descarga(_archivo_pdf.name))
        except Exception as e:
            logger.error(f'[ver_pdf_firmado_admin] Error al abrir PDF firmado: {e}')
            messages.error(request, 'No se pudo abrir el archivo firmado.')
            return redirect('liquidaciones:admin_lista')
    else:
        messages.error(request, 'El archivo firmado ya no está disponible.')
        return redirect('liquidaciones:admin_lista')


@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def ver_pdf_admin(request, pk):
    try:
        liquidacion = Liquidacion.objects.get(pk=pk)
    except Liquidacion.DoesNotExist:
        messages.error(request, 'La liquidación no existe.')
        return redirect('liquidaciones:admin_lista')
    archivo = liquidacion.archivo_pdf_liquidacion
    if archivo and archivo.name:
        try:
            apellido = liquidacion.tecnico.last_name or 'tecnico'
            año = liquidacion.año
            mes = f'{liquidacion.mes:02d}'
            nombre_archivo = f'liquidacion_{apellido}_{año}_{mes}_sin_firma.pdf'
            _archivo_pdf = archivo.open('rb')
            return FileResponse(_archivo_pdf, content_type='application/pdf', filename=_nombre_pdf_descarga(_archivo_pdf.name))
        except Exception as e:
            logger.error(f'[ver_pdf_admin] Error al abrir archivo PDF: {e}')
            messages.error(request, 'No se pudo abrir el archivo.')
            return redirect('liquidaciones:admin_lista')
    else:
        messages.error(request, 'El archivo ya no está disponible.')
        return redirect('liquidaciones:admin_lista')


def verificar_storage(request):
    return JsonResponse({
        "USE_CLOUDINARY": getattr(settings, 'USE_CLOUDINARY', False),
        "STORAGE_BACKEND": getattr(settings, 'DEFAULT_FILE_STORAGE', 'No definido')
    })


def _nombre_pdf_descarga(nombre):
    """Garantiza extensión PDF sin modificar el archivo almacenado."""
    nombre = Path(str(nombre or "documento")).name
    if not nombre.lower().endswith(".pdf"):
        nombre += ".pdf"
    return nombre



@login_required
@rol_requerido('admin', 'pm', 'rrhh', 'facturacion')
def descargar_pdf_firmado_admin(request, pk):
    """Descarga directa del PDF firmado desde el panel administrativo."""
    liquidacion = get_object_or_404(Liquidacion, pk=pk)

    archivo = liquidacion.pdf_firmado

    if not archivo or not archivo.name:
        raise Http404("El PDF firmado no está disponible.")

    apellido = liquidacion.tecnico.last_name or "tecnico"
    nombre_archivo = (
        f"liquidacion_{apellido}_{liquidacion.año}_"
        f"{liquidacion.mes:02d}.pdf"
    )

    try:
        archivo_abierto = archivo.open("rb")
    except Exception:
        logger.exception(
            "Error al abrir liquidación firmada %s", pk
        )
        raise Http404("No se pudo abrir el PDF firmado.")

    return FileResponse(
        archivo_abierto,
        content_type="application/pdf",
        as_attachment=True,
        filename=nombre_archivo,
    )
