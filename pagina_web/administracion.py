import csv
from datetime import date, timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.forms import modelform_factory
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods, require_safe

from .correos import enviar_aviso
from .forms import ConfiguracionForm, ImagenForm
from .models import Adjunto, Auditoria, Configuracion, Contenido, Imagen, Notificacion, Solicitud, Visita
from .permissions import gestion_web

CONTENIDOS = dict(Contenido.TIPOS)
TITULOS = {**CONTENIDOS, **dict(Solicitud.TIPOS), "multimedia": "Biblioteca multimedia",
           "notificaciones": "Notificaciones", "auditoria": "Auditoría", "seo": "SEO", "analitica": "Analítica", "aplicaciones": "Gestión digital"}
CAMPOS_BASE = "titulo slug categoria resumen descripcion imagen galeria orden activo destacado estado seo_titulo seo_descripcion"
EXTRAS = {
    "clientes": "servicios link", "proyectos": "cliente servicios region comuna fecha_inicio necesidad resultado fotografias_autorizadas",
    "servicios": "linea_comercial servicios",
    "portada": "link", "ofertas": "region comuna fecha_inicio fecha_cierre funciones requisitos experiencia jornada contrato vacantes",
}
MODULOS = ["portada", "corporativa", "servicios", "aplicaciones", "proyectos", "multimedia",
           "analitica", "notificaciones", "seo", "auditoria"]
GRUPOS = [("Cotizaciones", ("cotizaciones", "contacto")), ("Contratación", ("ofertas", "postulacion"))]


def auditoria(request, modulo, registro, accion, cambios=""):
    Auditoria.objects.create(usuario=request.user, modulo=modulo, registro=registro, accion=accion, cambios=cambios[:250])


def panel(request, plantilla, **contexto):
    return render(request, f"pagina_web/{plantilla}.html", {
        "menu": [(m, TITULOS[m]) for m in MODULOS],
        "grupos_menu": [(titulo, [(m, TITULOS[m]) for m in claves]) for titulo, claves in GRUPOS],
        **contexto,
    })


def grafico_diario(titulo, puntos, dias, inicio):
    por_dia = {punto["dia"]: punto["total"] for punto in puntos}
    maximo = max(por_dia.values(), default=0) or 1
    barras = []
    intervalo = max(dias // 6, 1)
    for indice in range(dias):
        dia = inicio + timedelta(days=indice)
        valor = por_dia.get(dia, 0)
        barras.append({
            "dia": dia, "valor": valor, "altura": round(100 * valor / maximo),
            "etiqueta": indice in (0, dias - 1) or indice % intervalo == 0 and indice < dias - 3,
        })
    return {"titulo": titulo, "barras": barras, "maximo": maximo, "total": sum(por_dia.values())}


@gestion_web
@require_safe
def dashboard(request, analitica=False):
    hoy = timezone.localdate()
    dias = request.GET.get("dias", "30")
    dias = int(dias) if dias in {"7", "30", "90"} else 30
    inicio = hoy - timedelta(days=dias - 1)
    visitas = Visita.objects.filter(dia__range=(inicio, hoy))
    solicitudes = Solicitud.objects.filter(creado__date__range=(inicio, hoy))
    total = visitas.aggregate(total=Sum("cantidad"))["total"] or 0
    indicadores = [
        ("Visitas en el período", total),
        ("Visitas de hoy", visitas.filter(dia=hoy).aggregate(total=Sum("cantidad"))["total"] or 0),
        ("Visitas del mes", Visita.objects.filter(dia__gte=hoy.replace(day=1)).aggregate(total=Sum("cantidad"))["total"] or 0),
        ("Cotizaciones nuevas", solicitudes.filter(tipo="cotizaciones", estado="Nueva").count()),
        ("Cotizaciones en seguimiento", solicitudes.filter(tipo="cotizaciones", estado__in=["En revisión", "Pendiente de información", "Cotizada"]).count()),
        ("Contactos nuevos", solicitudes.filter(tipo="contacto", estado="Nueva").count()),
        ("Postulaciones recibidas", solicitudes.filter(tipo="postulacion").count()),
        ("Postulaciones por revisar", solicitudes.filter(tipo="postulacion", estado__in=["Nueva", "En revisión"]).count()),
        ("Ofertas activas", Contenido.publicados("ofertas").count()),
        ("Avisos pendientes o fallidos", Notificacion.objects.exclude(estado="Enviado").count()),
        ("Solicitudes por cada 100 visitas", round(solicitudes.count() * 100 / total, 1) if total else "—"),
    ]
    graficos = [grafico_diario(
        "Visitas por día", visitas.values("dia").annotate(total=Sum("cantidad")).order_by(), dias, inicio
    )]
    conteos = list(solicitudes.annotate(dia=TruncDate("creado")).values("tipo", "dia")
                   .annotate(total=Count("pk")).order_by())
    for codigo, etiqueta in Solicitud.TIPOS:
        graficos.append(grafico_diario(etiqueta, (p for p in conteos if p["tipo"] == codigo), dias, inicio))
    ranking = list(visitas.filter(pagina__startswith="/web/servicios/").exclude(pagina="/web/servicios/")
                   .values("pagina").annotate(total=Sum("cantidad")).order_by("-total")[:10])
    nombres = {reverse("pagina_web:detalle_servicios", args=[slug]): titulo
               for slug, titulo in Contenido.objects.filter(tipo="servicios").values_list("slug", "titulo")}
    for fila in ranking:
        fila["titulo"] = nombres.get(fila["pagina"], fila["pagina"])
    regiones = list(solicitudes.exclude(region="").values("region").annotate(total=Count("pk")).order_by("-total")[:15])
    return panel(
        request, "dashboard", titulo="Analítica" if analitica else "Dashboard web",
        indicadores=indicadores, dias=dias, graficos=graficos, ranking=ranking, regiones=regiones,
        max_ranking=max((fila["total"] for fila in ranking), default=1),
        max_regiones=max((fila["total"] for fila in regiones), default=1),
        cotizaciones_recientes=solicitudes.filter(tipo="cotizaciones")[:6],
        postulaciones_recientes=solicitudes.filter(tipo="postulacion")[:6],
    )


def filtrar_solicitudes(request, modulo):
    qs = Solicitud.objects.filter(tipo=modulo).select_related("responsable", "oferta")
    if q := request.GET.get("q", "").strip()[:150]:
        qs = qs.filter(Q(nombre__icontains=q) | Q(correo__icontains=q) | Q(empresa__icontains=q) | Q(asunto__icontains=q))
    for campo in ("estado", "region", "especialidad"):
        if valor := request.GET.get(campo, "").strip()[:120]:
            qs = qs.filter(**{f"{campo}__iexact": valor})
    for parametro, operador in (("desde", "gte"), ("hasta", "lte")):
        try:
            fecha = date.fromisoformat(request.GET.get(parametro, ""))
        except ValueError:
            continue
        qs = qs.filter(**{f"creado__date__{operador}": fecha})
    for campo in ("experiencia", "oferta"):
        if (valor := request.GET.get(campo, "")) and valor.isascii() and valor.isdecimal() and len(valor) <= 9:
            qs = qs.filter(**{campo: valor})
    return qs


@gestion_web
@require_safe
def listado(request, modulo):
    if modulo not in TITULOS:
        raise Http404
    q = request.GET.get("q", "").strip()[:150]
    if modulo in CONTENIDOS or modulo == "seo":
        qs = Contenido.objects.all() if modulo == "seo" else Contenido.objects.filter(tipo=modulo)
        qs = qs.filter(Q(titulo__icontains=q) | Q(categoria__icontains=q)) if q else qs
        if estado := request.GET.get("estado"):
            qs = qs.filter(estado=estado)
    elif modulo in dict(Solicitud.TIPOS):
        qs = filtrar_solicitudes(request, modulo)
    elif modulo == "multimedia":
        qs = Imagen.objects.filter(Q(titulo__icontains=q) | Q(categoria__icontains=q)).order_by("-pk")
    elif modulo == "auditoria":
        qs = Auditoria.objects.select_related("usuario").filter(Q(modulo__icontains=q) | Q(accion__icontains=q))
    elif modulo == "notificaciones":
        qs = Notificacion.objects.select_related("solicitud").prefetch_related("historial").filter(Q(destino__icontains=q) | Q(estado__icontains=q)).order_by("-pk")
    else:
        raise Http404
    orden = request.GET.get("orden")
    if orden == "recientes":
        qs = qs.order_by("-pk")
    elif orden == "antiguos":
        qs = qs.order_by("pk")
    params = request.GET.copy()
    params.pop("page", None)
    return panel(request, "gestion_lista", modulo=modulo, titulo=TITULOS[modulo],
                 pagina=Paginator(qs, 25).get_page(request.GET.get("page")), filtros=params.urlencode(),
                 crear=modulo in CONTENIDOS or modulo == "multimedia", solicitudes=modulo in dict(Solicitud.TIPOS))


@gestion_web
@require_http_methods(["GET", "POST"])
def editar(request, modulo, pk=None):
    if modulo in CONTENIDOS or modulo == "seo":
        if modulo == "seo":
            item = get_object_or_404(Contenido, pk=pk)
            campos = ["seo_titulo", "seo_descripcion"]
        else:
            item = get_object_or_404(Contenido, tipo=modulo, pk=pk) if pk else Contenido(tipo=modulo)
            campos = f"{CAMPOS_BASE} {EXTRAS.get(modulo, '')}".split()
        formulario = modelform_factory(Contenido, fields=campos)
    elif modulo in dict(Solicitud.TIPOS):
        item = get_object_or_404(Solicitud, pk=pk, tipo=modulo)
        formulario = modelform_factory(Solicitud, fields=["estado", "responsable", "observaciones"])
    elif modulo == "multimedia":
        item = get_object_or_404(Imagen, pk=pk) if pk else Imagen()
        formulario = ImagenForm
    elif modulo == "configuracion":
        item = Configuracion.actual()
        formulario = ConfiguracionForm
    else:
        raise Http404
    estado_anterior = getattr(item, "estado", "")
    archivo_anterior = item.archivo.name if isinstance(item, Imagen) else ""
    form = formulario(request.POST if request.method == "POST" else None,
                      request.FILES if request.method == "POST" else None, instance=item)
    if isinstance(item, Solicitud):
        from django import forms
        form.fields["estado"] = forms.ChoiceField(choices=[(x, x) for x in Solicitud.ESTADOS[modulo]])
        form.fields["responsable"].queryset = form.fields["responsable"].queryset.filter(
            Q(is_superuser=True) | Q(roles__nombre__in=["admin", "facturacion"]), is_active=True
        ).distinct()
    valido = request.method == "POST" and form.is_valid()
    if valido and isinstance(item, Contenido):
        if Contenido.objects.filter(tipo=item.tipo, slug=item.slug).exclude(pk=item.pk).exists():
            form.add_error("slug", "Ya existe un contenido de este tipo con ese slug.")
        if item.tipo == "proyectos" and item.estado == "publicado":
            for campo in ("region", "necesidad", "descripcion", "resultado", "imagen", "fecha_inicio", "fotografias_autorizadas"):
                if not getattr(item, campo):
                    form.add_error(campo, "Completa este dato para publicar el proyecto.")
            if item.fecha_inicio and item.fecha_inicio > timezone.localdate():
                form.add_error("fecha_inicio", "Registra una fecha de ejecución ya cumplida.")
        if item.fecha_inicio and item.fecha_cierre and item.fecha_cierre < item.fecha_inicio:
            form.add_error("fecha_cierre", "El cierre debe ser posterior a la fecha de inicio.")
    if valido and not form.errors:
        with transaction.atomic():
            obj = form.save(commit=False)
            if isinstance(obj, Contenido):
                obj.editor = request.user
            obj.save()
            form.save_m2m()
            accion = "Crear" if not pk and modulo != "configuracion" else "Modificar"
            detalle = ", ".join(form.changed_data)
            if estado_anterior and estado_anterior != obj.estado:
                accion = "Cambiar estado"
                detalle = f"{estado_anterior} → {obj.estado}"
            auditoria(request, modulo, obj.pk, accion, detalle)
            if archivo_anterior and archivo_anterior != obj.archivo.name:
                transaction.on_commit(lambda: obj.archivo.storage.delete(archivo_anterior), robust=True)
        messages.success(request, "Cambios guardados.")
        return redirect("pagina_web:configuracion") if modulo == "configuracion" else redirect("pagina_web:editar", modulo, obj.pk)
    historial = Auditoria.objects.filter(modulo=modulo, registro=pk).select_related("usuario")[:30] if pk else []
    return panel(request, "gestion_editar", titulo=TITULOS.get(modulo, "Configuración"), form=form,
                 item=item, modulo=modulo, historial=historial, solicitud=isinstance(item, Solicitud),
                 contenido=isinstance(item, Contenido))


@gestion_web
@require_safe
def descargar(request, pk):
    adjunto = get_object_or_404(Adjunto.objects.select_related("solicitud"), pk=pk)
    archivo = adjunto.archivo.open("rb")
    auditoria(request, adjunto.solicitud.tipo, adjunto.solicitud_id, "Descargar documento")
    response = FileResponse(archivo, as_attachment=True, filename=adjunto.nombre, content_type="application/octet-stream")
    response["X-Content-Type-Options"] = "nosniff"
    return response


@gestion_web
@require_safe
def imagen_gestion(request, pk):
    imagen = get_object_or_404(Imagen, pk=pk)
    return FileResponse(imagen.archivo.open("rb"), content_type="image/webp")


@gestion_web
@require_safe
def previa(request, pk):
    item = get_object_or_404(Contenido.objects.select_related("imagen"), pk=pk)
    return render(request, "pagina_web/detalle.html", {"item": item, "titulo": item.titulo,
                  "tipo": item.tipo, "preview": True, "config": Configuracion.actual()})


@gestion_web
@require_POST
def reintentar(request, pk):
    aviso = get_object_or_404(Notificacion.objects.select_related("solicitud"), pk=pk)
    auditoria(request, "notificaciones", pk, "Reintentar")
    Notificacion.objects.filter(pk=pk, estado="Enviando", actualizado__lt=timezone.now()-timedelta(minutes=15)).update(estado="Fallido")
    enviar_aviso(aviso, request.build_absolute_uri("/").rstrip("/"))
    return redirect("pagina_web:gestion_lista", "notificaciones")


@gestion_web
@require_POST
def eliminar(request, modulo, pk):
    with transaction.atomic():
        if modulo == "multimedia":
            imagen = get_object_or_404(Imagen.objects.select_for_update(), pk=pk)
            if imagen.portadas.exists() or imagen.galerias.exists() or Configuracion.objects.filter(Q(logo=imagen) | Q(favicon=imagen)).exists():
                messages.error(request, "Esta imagen está vinculada a contenido.")
                return redirect("pagina_web:editar", modulo, pk)
            archivos = [imagen.archivo]
            from django.db.models.deletion import ProtectedError
            try:
                imagen.delete()
            except ProtectedError:
                messages.error(request, "Esta imagen está vinculada a contenido.")
                return redirect("pagina_web:editar", modulo, pk)
        elif modulo == "postulacion":
            solicitud = get_object_or_404(Solicitud.objects.select_for_update(), pk=pk, tipo=modulo, estado="Archivada")
            archivos = [adjunto.archivo for adjunto in solicitud.adjuntos.all()]
            solicitud.delete()
        else:
            raise Http404
        auditoria(request, modulo, pk, "Eliminar")
        for archivo in archivos:
            transaction.on_commit(lambda campo=archivo: campo.delete(save=False), robust=True)
    messages.success(request, "Registro eliminado.")
    return redirect("pagina_web:gestion_lista", modulo)


@gestion_web
@require_safe
def exportar(request, modulo):
    if modulo not in dict(Solicitud.TIPOS):
        raise Http404
    respuesta = HttpResponse(content_type="text/csv; charset=utf-8")
    respuesta["Content-Disposition"] = f'attachment; filename="{modulo}.csv"'
    respuesta.write("\ufeff")
    escritor = csv.writer(respuesta)
    escritor.writerow(["Referencia", "Nombre", "Empresa", "Correo", "Región", "Estado", "Fecha"])
    for item in filtrar_solicitudes(request, modulo).iterator():
        valores = [str(item.referencia), item.nombre, item.empresa, item.correo, item.region, item.estado, str(item.creado.date())]
        escritor.writerow(["'" + x if x.lstrip().startswith(("=", "+", "-", "@")) or x.startswith(("\t", "\r", "\n")) else x for x in valores])
    auditoria(request, modulo, 0, "Exportar")
    return respuesta
