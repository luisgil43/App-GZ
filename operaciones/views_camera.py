import math

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_http_methods

from usuarios.decoradores import rol_requerido
from .models import EvidenciaFoto, RequisitoFoto, ServicioCotizado, SesionFotoTecnico
from .views_fotos import _norm_title, upload_evidencias_ajax
from .permisos_fotos import _ORIGEN_CAMARA


def _sellar_captura_movil(archivo, fecha, lat, lng, accuracy, direccion):
    from io import BytesIO
    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    with Image.open(archivo) as original:
        imagen = ImageOps.exif_transpose(original).convert("RGB")
    ancho, alto = imagen.size
    tamano = max(14, round(min(ancho, alto) * 0.037))
    for nombre in (
        "DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ):
        try:
            fuente = ImageFont.truetype(nombre, tamano)
            break
        except OSError:
            continue
    else:
        fuente = ImageFont.load_default(size=tamano)
    dibujo = ImageDraw.Draw(imagen)
    textos = (
        timezone.localtime(fecha).strftime("%d-%m-%Y, %H:%M"),
        f"{lat:.6f}, {lng:.6f} ±{round(accuracy)} m",
        direccion or "Dirección no disponible",
    )
    ancho_maximo = ancho * 0.88
    sello = []
    for texto in textos:
        linea = ""
        for palabra in texto.split():
            candidata = f"{linea} {palabra}".strip()
            if linea and dibujo.textlength(candidata, font=fuente) > ancho_maximo:
                sello.append(linea)
                linea = ""
            for letra in palabra:
                candidata = linea + letra
                if linea and dibujo.textlength(candidata, font=fuente) > ancho_maximo:
                    sello.append(linea)
                    linea = letra
                else:
                    linea = candidata
            linea += " "
        if linea.strip():
            sello.append(linea.strip())
    for indice, linea in enumerate(sello):
        dibujo.text((ancho / 2, alto * 0.02 + indice * tamano * 1.2), linea,
                    font=fuente, anchor="mt", fill="white",
                    stroke_width=max(2, round(tamano * 0.06)), stroke_fill="#171717")
    salida = BytesIO()
    imagen.save(salida, "JPEG", quality=92)
    return SimpleUploadedFile("captura.jpg", salida.getvalue(), content_type="image/jpeg")


def _pendientes(asignacion):
    completados = {
        _norm_title(titulo)
        for titulo in EvidenciaFoto.objects.filter(
            tecnico_sesion__sesion_id=asignacion.sesion_id,
            requisito__isnull=False,
        ).values_list("requisito__titulo", flat=True)
    }
    pendientes = []
    vistos = set()
    for requisito in RequisitoFoto.objects.filter(
        tecnico_sesion=asignacion, activo=True
    ).order_by("orden", "pk"):
        titulo = _norm_title(requisito.titulo)
        if titulo not in completados and titulo not in vistos:
            pendientes.append({
                "id": requisito.pk,
                "titulo": requisito.titulo,
                "etapa": requisito.get_etapa_display(),
            })
            vistos.add(titulo)
    return pendientes


@login_required
@rol_requerido("usuario")
@require_http_methods(["GET", "POST"])
def camera_take(request, pk):
    asignacion = get_object_or_404(
        SesionFotoTecnico.objects.select_related("sesion__servicio"),
        pk=pk, tecnico=request.user,
    )
    servicio = get_object_or_404(
        ServicioCotizado,
        pk=asignacion.sesion.servicio_id,
        trabajadores_asignados=request.user,
    )

    if request.method == "POST":
        mobile = request.headers.get("Accept") == "application/vnd.gz-services.mobile-assignment+json"
        gallery = mobile and request.POST.get("origen") == "galeria"
        if mobile:
            from .views import _mobile_assignment_allowed
            if not _mobile_assignment_allowed(request):
                return JsonResponse({"ok": False, "error": "Tu sesión de usuario no está activa."}, status=403)
        if gallery:
            try:
                fecha = parse_datetime(request.POST.get("client_taken_at", ""))
                requisito_id = int(request.POST.get("req_id", ""))
                if fecha is None or timezone.is_naive(fecha):
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                return JsonResponse({"ok": False, "error": "La selección no tiene fecha o requerimiento válido."}, status=400)
            with transaction.atomic():
                type(asignacion.sesion).objects.select_for_update().get(pk=asignacion.sesion_id)
                asignacion.refresh_from_db()
                if not servicio.trabajadores_asignados.filter(pk=request.user.pk).exists():
                    return JsonResponse({"ok": False, "error": "Ya no estás asignado a este servicio."}, status=403)
                existente = EvidenciaFoto.objects.filter(
                    tecnico_sesion=asignacion, requisito_id=requisito_id, client_taken_at=fecha,
                ).first()
                if existente:
                    return JsonResponse({"ok": True, "evidencia": {"id": existente.pk}})
                if request.POST.get("req_id") not in {str(item["id"]) for item in _pendientes(asignacion)}:
                    return JsonResponse({"ok": False, "error": "El requerimiento ya está cubierto o no está disponible."}, status=409)
                return upload_evidencias_ajax(request, pk=asignacion.pk)

        try:
            lat = float(request.POST.get("lat", ""))
            lng = float(request.POST.get("lng", ""))
            acc = float(request.POST.get("acc", ""))
            fecha = parse_datetime(request.POST.get("client_taken_at", ""))
            if (
                not all(math.isfinite(valor) for valor in (lat, lng, acc))
                or not -90 <= lat <= 90 or not -180 <= lng <= 180
                or acc < 0 or fecha is None or timezone.is_naive(fecha)
            ):
                raise ValueError
            requisito_id = int(request.POST["req_id"]) if request.POST.get("req_id") else None
        except (ValueError, TypeError, OverflowError):
            return JsonResponse(
                {"ok": False, "error": "La captura no tiene fecha o ubicación válida."},
                status=400,
            )

        # Serializar confirmaciones del equipo y permitir reintentar la misma captura.
        with transaction.atomic():
            type(asignacion.sesion).objects.select_for_update().get(
                pk=asignacion.sesion_id
            )
            asignacion.refresh_from_db()
            if not servicio.trabajadores_asignados.filter(pk=request.user.pk).exists():
                return JsonResponse(
                    {"ok": False, "error": "Ya no estás asignado a este servicio."},
                    status=403,
                )

            existente = EvidenciaFoto.objects.filter(
                tecnico_sesion=asignacion,
                requisito_id=requisito_id,
                client_taken_at=fecha,
                lat=lat, lng=lng,
            ).first()
            if existente:
                return JsonResponse({
                    "ok": True,
                    "evidencia": {"id": existente.pk},
                    "requisitos": _pendientes(asignacion),
                })

            abierta = asignacion.estado == "en_proceso" or (
                asignacion.estado == "rechazado_supervisor"
                and asignacion.reintento_habilitado
            )
            if not abierta:
                return JsonResponse(
                    {"ok": False, "error": "La asignación no está abierta para subir fotos."},
                    status=403,
                )
            if requisito_id and requisito_id not in {
                requisito["id"] for requisito in _pendientes(asignacion)
            }:
                return JsonResponse(
                    {"ok": False, "error": "El requerimiento ya está cubierto o no está disponible."},
                    status=409,
                )

            if mobile:
                from PIL import Image
                archivo = request.FILES.get("imagen")
                if not archivo:
                    return JsonResponse({"ok": False, "error": "No llegó la imagen."}, status=400)
                try:
                    request.FILES["imagen"] = _sellar_captura_movil(
                        archivo, fecha, lat, lng, acc,
                        request.POST.get("direccion_manual", "").strip()[:500],
                    )
                except (OSError, ValueError, Image.DecompressionBombError):
                    return JsonResponse({"ok": False, "error": "No se pudo preparar el sello de la foto."}, status=400)

            respuesta = upload_evidencias_ajax(
                request,
                pk=asignacion.pk,
                _origen_camara=_ORIGEN_CAMARA,
            )
            return respuesta

    abierta = asignacion.estado == "en_proceso" or (
        asignacion.estado == "rechazado_supervisor"
        and asignacion.reintento_habilitado
    )
    if not abierta:
        return JsonResponse(
            {"ok": False, "error": "La asignación no está abierta para tomar fotos."},
            status=403,
        )

    pendientes = _pendientes(asignacion)
    if request.GET.get("formato") == "json":
        return JsonResponse({"ok": True, "requisitos": pendientes})

    seleccionado = request.GET.get("req_id", "")
    validos = {str(requisito["id"]) for requisito in pendientes}
    if seleccionado and seleccionado not in validos:
        return JsonResponse(
            {"ok": False, "error": "El requerimiento ya está cubierto o no está disponible."},
            status=409,
        )

    return render(request, "operaciones/fotos_camera_take.html", {
        "a": asignacion,
        "servicio": servicio,
        "requisitos_camera": pendientes,
        "requisito_seleccionado": seleccionado,
        "proyecto_especial": asignacion.sesion.proyecto_especial,
    })
