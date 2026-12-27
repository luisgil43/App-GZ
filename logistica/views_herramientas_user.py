from __future__ import annotations

import json
from functools import wraps
from io import BytesIO

from PIL import Image, ImageDraw

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers, patch_vary_headers

from usuarios.decoradores import rol_requerido

from .forms_herramientas import InventarioUploadForm, RejectAssignmentForm
from .models import HerramientaAsignacion, HerramientaInventario


def _must_user(request):
    return bool(getattr(request.user, "es_usuario", False))


def _respuesta_movil(datos, status=200):
    respuesta = JsonResponse(datos, status=status)
    add_never_cache_headers(respuesta)
    patch_vary_headers(respuesta, ("Accept",))
    return respuesta


def _logistica_movil(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        from operaciones.views import _mobile_assignment_allowed, _mobile_assignment_request

        request.logistica_movil = _mobile_assignment_request(request)
        if not request.logistica_movil:
            return view(request, *args, **kwargs)
        if not _must_user(request) or not _mobile_assignment_allowed(request):
            return _respuesta_movil({"message": "Tu sesión de usuario no está activa."}, 403)
        try:
            if request.method == "POST":
                with transaction.atomic():
                    return view(request, *args, **kwargs)
            return view(request, *args, **kwargs)
        except Http404:
            return _respuesta_movil({"message": "La asignación ya no está disponible."}, 404)

    return wrapper


def _fecha_movil(fecha):
    return timezone.localtime(fecha).strftime("%d/%m/%Y %H:%M") if fecha else None


def _nombre_movil(usuario):
    return (usuario.get_full_name() or usuario.username) if usuario else None


def _herramienta_movil(a):
    h = a.herramienta
    ultimo = a.last_inv.estado if a.last_inv else None
    return {
        "id": a.pk, "nombre": h.nombre, "descripcion": h.descripcion,
        "serial": h.serial, "cantidad": a.cantidad_entregada, "valor": h.valor_comercial,
        "fecha": _fecha_movil(a.asignado_at), "asignadoPor": _nombre_movil(a.asignado_por),
        "estado": a.estado, "estadoTexto": a.get_estado_display(),
        "comentario": a.comentario_rechazo, "inventario": ultimo,
        "solicitado": h.inventory_required,
        "puedeSubir": a.estado == "aceptada" and h.inventory_required and ultimo in (None, "rechazado"),
    }


def _registrar_firma_movil(request):
    usuario = get_user_model().objects.select_for_update().get(pk=request.user.pk)
    if usuario.firma_digital:
        return _respuesta_movil({"message": "Tu firma digital ya está registrada."})
    try:
        trazos = json.loads(request.POST["firma"])
        if not isinstance(trazos, list) or not 1 <= len(trazos) <= 100:
            raise ValueError
        imagen = Image.new("RGBA", (800, 400), (255, 255, 255, 0))
        dibujo = ImageDraw.Draw(imagen)
        total = 0
        for trazo in trazos:
            if not isinstance(trazo, list) or len(trazo) < 2:
                raise ValueError
            total += len(trazo)
            if total > 2500:
                raise ValueError
            puntos = []
            for x, y in trazo:
                if not (0 <= x <= 1 and 0 <= y <= 1):
                    raise ValueError
                puntos.append((round(x * 799), round(y * 399)))
            dibujo.line(puntos, fill=(15, 23, 42, 255), width=5, joint="curve")
    except (KeyError, TypeError, ValueError, OverflowError):
        return _respuesta_movil({"message": "Dibuja una firma válida e inténtalo de nuevo."}, 400)
    archivo = BytesIO()
    imagen.save(archivo, format="PNG")
    usuario.firma_digital.save(f"usuario_{usuario.pk}_firma.png", ContentFile(archivo.getvalue()))
    return _respuesta_movil({"message": "Firma digital registrada."})


@login_required
@rol_requerido("usuario")
@_logistica_movil
def mis_herramientas(request):
    """
    Usuario ve SOLO sus asignaciones ACTIVAS.
    Solo muestra asignaciones con cantidad_entregada > 0.
    Inventario: estado real según último inventario de su asignación.
    """
    if not _must_user(request):
        return HttpResponseForbidden("No tienes permiso.")

    q = (request.GET.get("q") or "").strip()
    estado_asig = (request.GET.get("estado") or "").strip()
    cantidad = (request.GET.get("cantidad") or "20").strip()
    page_number = (request.GET.get("page") or "1").strip()

    try:
        per_page = int(cantidad)
    except Exception:
        per_page = 20
    if per_page not in (5, 10, 20, 50, 100):
        per_page = 20

    qs = (
        HerramientaAsignacion.objects
        .select_related("herramienta", "asignado_por")
        .filter(asignado_a=request.user, active=True)
        .filter(cantidad_entregada__gt=0)   # ✅ regla: si no tiene cantidad, no aparece
        .order_by("-asignado_at", "-id")
    )

    if q:
        qs = qs.filter(
            Q(herramienta__nombre__icontains=q) |
            Q(herramienta__serial__icontains=q) |
            Q(herramienta__descripcion__icontains=q)
        )

    if estado_asig:
        qs = qs.filter(estado=estado_asig)

    paginator = Paginator(qs, per_page)
    pagina = paginator.get_page(page_number)

    # último inventario SOLO para asignaciones que están en esta página
    asig_ids = [a.id for a in pagina.object_list]
    latest_inv_by_asig = {}
    if asig_ids:
        invs = (
            HerramientaInventario.objects
            .filter(asignacion_id__in=asig_ids)
            .select_related("revisado_por")
            .order_by("-created_at", "-id")
        )
        for inv in invs:
            if inv.asignacion_id not in latest_inv_by_asig:
                latest_inv_by_asig[inv.asignacion_id] = inv

    for a in pagina.object_list:
        a.last_inv = latest_inv_by_asig.get(a.id)

    pendientes = [a for a in pagina.object_list if a.estado == "pendiente"]

    if request.logistica_movil:
        return _respuesta_movil({
            "api": "gz-mobile-tools-v1",
            "filas": [_herramienta_movil(a) for a in pagina.object_list],
            "pagina": pagina.number, "paginas": paginator.num_pages, "total": paginator.count,
            "estados": HerramientaAsignacion.ESTADO_CHOICES,
            "firma": request.user.firma_digital.url if request.user.firma_digital else None,
        })

    return render(request, "logistica/user_mis_herramientas.html", {
        "pagina": pagina,
        "pendientes": pendientes,
        "q": q,
        "estado": estado_asig,
        "cantidad": str(per_page),
        "ESTADO_ASIG_CHOICES": HerramientaAsignacion.ESTADO_CHOICES,
    })

@login_required
@rol_requerido("usuario")
@_logistica_movil
def aceptar_herramientas(request):
    """
    Aceptación masiva o individual:
    - Llega POST con asignaciones[] (ids)
    - Si no tiene firma_digital: redirige a registrar firma
    - No se puede dejar aceptada sin firma
    """
    if request.method != "POST":
        raise Http404()

    if not _must_user(request):
        return HttpResponseForbidden("No tienes permiso.")

    if request.logistica_movil and "firma" in request.POST:
        return _registrar_firma_movil(request)
    if not getattr(request.user, "firma_digital", None):
        if request.logistica_movil:
            return _respuesta_movil({"message": "Debes registrar tu firma digital para aceptar herramientas."}, 409)
        next_url = (request.POST.get("next") or reverse("logistica:mis_herramientas")).strip()
        messages.error(request, "Debes registrar tu firma digital para aceptar herramientas.")
        return redirect(f"{reverse('dashboard:registrar_firma_usuario')}?next={next_url}")

    ids = request.POST.getlist("asignaciones")
    if not ids:
        if request.logistica_movil:
            return _respuesta_movil({"message": "Selecciona al menos una herramienta."}, 400)
        messages.warning(request, "Selecciona al menos una herramienta.")
        return redirect("logistica:mis_herramientas")

    qs = (
        HerramientaAsignacion.objects
        .select_related("herramienta")
        .filter(pk__in=ids, asignado_a=request.user, active=True)
    )

    if request.logistica_movil:
        qs = qs.filter(cantidad_entregada__gt=0).select_for_update().order_by("pk")

    updated = 0
    now = timezone.now()
    for a in qs:
        if a.estado != "pendiente":
            continue
        a.estado = "aceptada"
        a.aceptado_at = now
        a.comentario_rechazo = None
        a.rechazado_at = None
        a.save(update_fields=["estado", "aceptado_at", "comentario_rechazo", "rechazado_at"])

        # reflejar estado herramienta
        h = a.herramienta
        if h.status != "asignada":
            h.status = "asignada"
            h.save(update_fields=["status", "updated_at"])

        updated += 1

    if request.logistica_movil:
        if not updated:
            return _respuesta_movil({"message": "Las herramientas seleccionadas ya no están pendientes."}, 409)
        return _respuesta_movil({"message": f"Aceptaste {updated} herramienta(s) con tu firma digital."})

    if updated:
        messages.success(request, f"✅ Aceptaste {updated} herramienta(s). Queda registro con tu firma digital.")
    else:
        messages.info(request, "No había herramientas pendientes para aceptar.")

    return redirect("logistica:mis_herramientas")


@login_required
@rol_requerido("usuario")
@_logistica_movil
def rechazar_herramienta(request, asignacion_id: int):
    """
    Rechazo individual:
    - Modal en template manda POST con comentario
    - Queda como rechazada, con comentario visible al usuario y admin.
    """
    if not _must_user(request):
        return HttpResponseForbidden("No tienes permiso.")

    asignaciones = HerramientaAsignacion.objects.select_related("herramienta")
    if request.logistica_movil:
        asignaciones = asignaciones.filter(cantidad_entregada__gt=0)
        if request.method == "POST":
            asignaciones = asignaciones.select_for_update()
    a = get_object_or_404(
        asignaciones,
        pk=asignacion_id,
        asignado_a=request.user,
        active=True,
    )

    if request.method != "POST":
        raise Http404()

    form = RejectAssignmentForm(request.POST)
    if not form.is_valid():
        if request.logistica_movil:
            return _respuesta_movil({"message": "Debes escribir un comentario para rechazar."}, 400)
        messages.error(request, "Debes escribir un comentario para rechazar.")
        return redirect("logistica:mis_herramientas")

    if request.logistica_movil and a.estado != "pendiente":
        return _respuesta_movil({"message": "Esta asignación ya no está pendiente."}, 409)

    if a.estado == "aceptada":
        messages.error(request, "Esta herramienta ya fue aceptada. Si hay un problema, contacta a logística.")
        return redirect("logistica:mis_herramientas")

    now = timezone.now()
    a.estado = "rechazada"
    a.comentario_rechazo = form.cleaned_data["comentario"]
    a.rechazado_at = now
    a.save(update_fields=["estado", "comentario_rechazo", "rechazado_at"])

    if request.logistica_movil:
        return _respuesta_movil({"message": "Herramienta rechazada."})

    messages.warning(request, "❌ Herramienta rechazada. Se notificará a logística (si aplica).")
    return redirect("logistica:mis_herramientas")


@login_required
@rol_requerido("usuario")
@_logistica_movil
def subir_inventario(request, asignacion_id: int):
    """
    Usuario sube foto de inventario.
    - Solo si inventory_required=True
    - Tras subir, queda "pendiente revisión" y se deshabilita el botón (inventory_required=False)
    - Si admin rechaza, se vuelve a habilitar (reject() deja inventory_required=True)
    """
    if not _must_user(request):
        return HttpResponseForbidden("No tienes permiso.")

    asignaciones = HerramientaAsignacion.objects.select_related("herramienta")
    if request.logistica_movil:
        asignaciones = asignaciones.filter(cantidad_entregada__gt=0)
        if request.method == "POST":
            asignaciones = asignaciones.select_for_update()
    a = get_object_or_404(
        asignaciones,
        pk=asignacion_id,
        asignado_a=request.user,
        active=True,
    )
    h = a.herramienta

    if request.logistica_movil and (request.method != "POST" or a.estado != "aceptada"):
        return _respuesta_movil({"message": "La asignación debe estar aceptada para enviar un inventario."}, 409)

    if not h.inventory_required:
        if request.logistica_movil:
            return _respuesta_movil({"message": "Esta herramienta no tiene inventario solicitado."}, 409)
        messages.info(request, "Esta herramienta no tiene inventario solicitado.")
        return redirect("logistica:mis_herramientas")

    # 🚫 si ya hay un inventario pendiente para esta asignación, no dejar subir otro
    already_pending = HerramientaInventario.objects.filter(asignacion=a, estado="pendiente").exists()
    if already_pending:
        if request.logistica_movil:
            return _respuesta_movil({"message": "Ya enviaste un inventario y está pendiente de revisión."}, 409)
        messages.info(request, "Ya enviaste un inventario y está pendiente de revisión.")
        return redirect("logistica:mis_herramientas")

    if request.method == "POST":
        form = InventarioUploadForm(request.POST, request.FILES)
        if form.is_valid():
            inv = form.save(commit=False)
            inv.herramienta = h
            inv.asignacion = a
            inv.estado = "pendiente"
            inv.save()

            # ✅ bloquear botón hasta revisión
            h.inventory_required = False
            h.save(update_fields=["inventory_required", "updated_at"])

            if request.logistica_movil:
                return _respuesta_movil({"message": "Inventario enviado. Queda pendiente de revisión."})

            messages.success(request, "📸 Inventario enviado. Queda pendiente de revisión.")
            return redirect("logistica:mis_herramientas")

        if request.logistica_movil:
            return _respuesta_movil({"message": "No se pudo subir la foto. Revisa el archivo."}, 400)

        messages.error(request, "No se pudo subir la foto. Revisa el archivo.")
    else:
        form = InventarioUploadForm()

    return render(request, "logistica/user_inventario_subir.html", {
        "asignacion": a,
        "herramienta": h,
        "form": form,
    })


@login_required
@rol_requerido("usuario")
@_logistica_movil
def historial_inventario(request, asignacion_id: int):
    """
    Usuario ve historial de inventarios SOLO de su asignación.
    """
    if not _must_user(request):
        return HttpResponseForbidden("No tienes permiso.")

    asignaciones = HerramientaAsignacion.objects.select_related("herramienta")
    if request.logistica_movil:
        asignaciones = asignaciones.filter(cantidad_entregada__gt=0)
        if request.method == "POST":
            asignaciones = asignaciones.select_for_update()
    a = get_object_or_404(
        asignaciones,
        pk=asignacion_id,
        asignado_a=request.user,
        active=True,
    )

    invs = (
        HerramientaInventario.objects
        .filter(asignacion=a)
        .select_related("revisado_por")
        .order_by("-created_at")
    )

    if request.logistica_movil:
        return _respuesta_movil({"inventarios": [{
            "id": inv.pk, "fecha": _fecha_movil(inv.created_at),
            "estado": inv.estado, "estadoTexto": inv.get_estado_display(),
            "revisadoPor": _nombre_movil(inv.revisado_por),
            "revisado": _fecha_movil(inv.revisado_at),
            "motivo": inv.motivo_rechazo, "foto": inv.foto.url if inv.foto else None,
        } for inv in invs]})

    return render(request, "logistica/user_inventario_historial.html", {
        "asignacion": a,
        "herramienta": a.herramienta,
        "inventarios": list(invs),
    })
