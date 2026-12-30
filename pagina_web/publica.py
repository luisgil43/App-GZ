import json
from pathlib import Path
from uuid import uuid4

from django.core.exceptions import SuspiciousOperation
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_http_methods, require_safe

from .correos import enviar_aviso
from .forms import SolicitudForm
from .models import Adjunto, Configuracion, Contenido, Imagen, Notificacion, Solicitud, Visita

TITULOS = {"nosotros": "Quiénes somos", "servicios": "Servicios", "proyectos": "Proyectos ejecutados",
           "ofertas": "Trabaja con nosotros", "privacidad": "Política de privacidad"}


def pagina(request, plantilla, **datos):
    config = datos.pop("config", None) or Configuracion.actual()
    agente = request.headers.get("User-Agent", "").lower()
    if request.method == "GET" and agente and not any(x in agente for x in ("bot", "crawler", "spider", "headless")):
        dispositivo = "Tablet" if "ipad" in agente or "tablet" in agente else "Móvil" if "mobile" in agente else "Escritorio"
        visita, _ = Visita.objects.get_or_create(dia=timezone.localdate(), pagina=request.path[:200], dispositivo=dispositivo)
        Visita.objects.filter(pk=visita.pk).update(cantidad=F("cantidad") + 1)
    estructura = None
    if plantilla == "inicio":
        empresa = {
            "@context": "https://schema.org", "@type": "Organization", "name": config.marca,
            "legalName": config.razon_social, "url": request.build_absolute_uri(request.path),
            "address": {"@type": "PostalAddress", "streetAddress": config.direccion, "addressCountry": "CL"},
        }
        estructura = mark_safe(json.dumps(empresa).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
    return render(request, f"pagina_web/{plantilla}.html", {
        "config": config, "hay_proyectos": Contenido.publicados("proyectos").exists(), "estructura": estructura, "canonical": request.build_absolute_uri(request.path), **datos
    })


@require_safe
def inicio(request):
    config = Configuracion.actual()
    return pagina(request, "inicio", config=config, titulo="Infraestructura de telecomunicaciones",
                  app_miltel=Contenido.publicados("aplicaciones").filter(slug="miltel").first(),
                  nosotros=Contenido.publicados("corporativa").first(),
                  proyectos=Contenido.publicados("proyectos")[:3],
                  servicios=Contenido.publicados("servicios").filter(linea_comercial=True))


@require_safe
def aplicaciones(request):
    item = Contenido.publicados("aplicaciones").prefetch_related("galeria").filter(slug="miltel").first()
    return pagina(request, "aplicaciones", titulo="Gestión digital", item=item,
                  seo=item.seo_descripcion if item else "Conoce Miltel, nuestra app de gestión en terreno.")


@require_safe
def listado(request, tipo, slug=None):
    config = Configuracion.actual()
    registros = Contenido.publicados({"nosotros": "corporativa"}.get(tipo, tipo))
    if tipo == "servicios" and slug is None:
        return pagina(request, "servicios", config=config, titulo=TITULOS[tipo], tipo=tipo,
                      servicios=registros.filter(linea_comercial=True))
    if tipo == "proyectos" and slug is None and not registros.exists():
        raise Http404
    item = get_object_or_404(registros, slug=slug) if slug else None
    if not item and tipo in {"nosotros", "privacidad"}:
        item = registros.first()
    relacionados = Contenido.publicados("servicios").filter(pk__in=item.servicios.values("pk")) if item else []
    linea_cotizacion = item
    if tipo == "servicios" and item and not item.linea_comercial:
        linea_cotizacion = Contenido.publicados("servicios").filter(linea_comercial=True, servicios=item).first()
    plantilla = "detalle" if item else "listado"
    return pagina(request, plantilla, config=config, relacionados=relacionados, linea_cotizacion=linea_cotizacion,
                  titulo=item.titulo if item else TITULOS[tipo], tipo=tipo,
                  item=item, registros=Paginator(registros, 12).get_page(request.GET.get("page")) if not item else [], seo=item.seo_descripcion if item else "")


@require_http_methods(["GET", "POST"])
def solicitar(request, tipo, slug=None):
    config = Configuracion.actual()
    oferta = get_object_or_404(Contenido.publicados("ofertas"), slug=slug) if slug else None
    titulo = "Conversemos sobre tu próximo proyecto" if tipo == "contacto" else dict(Solicitud.TIPOS)[tipo]
    servicio = Contenido.publicados("servicios").filter(linea_comercial=True, slug=request.GET.get("servicio")).first()
    form = SolicitudForm(request.POST if request.method == "POST" else None,
                         request.FILES if request.method == "POST" else None, tipo=tipo,
                         config=config, initial={"clave_envio": uuid4(), "servicios": [servicio.pk] if servicio else []})
    if request.method == "POST":
        max_archivos = {"contacto": 0, "postulacion": 1, "cotizaciones": 5}[tipo]
        if set(request.FILES) - {"adjunto"} or len(request.FILES.getlist("adjunto")) > max_archivos:
            raise SuspiciousOperation("Cantidad de documentos no admitida.")
        if form.is_valid():
            guardados = []
            try:
                with transaction.atomic():
                    solicitud = form.save(commit=False)
                    solicitud.tipo = tipo
                    if oferta:
                        solicitud.oferta = get_object_or_404(Contenido.publicados("ofertas").select_for_update(of=("self",)), pk=oferta.pk)
                    solicitud.save()
                    form.save_m2m()
                    for archivo in form.cleaned_data.get("adjunto", []):
                        guardado = Adjunto(solicitud=solicitud, nombre=Path(archivo.name).name[:150], archivo=archivo)
                        guardado.save()
                        guardados.append(guardado.archivo)
                    avisos = [Notificacion(solicitud=solicitud, destino=email) for email in config.destinatarios.split()]
                    if config.confirmar_por_correo:
                        avisos.append(Notificacion(solicitud=solicitud, destino=solicitud.correo, confirmacion=True))
                    Notificacion.objects.bulk_create(avisos)
                    origen = request.build_absolute_uri("/").rstrip("/")
                    for aviso in avisos:
                        transaction.on_commit(lambda aviso=aviso: enviar_aviso(aviso, origen), robust=True)
            except IntegrityError:
                for campo in guardados:
                    campo.delete(save=False)
                if not Solicitud.objects.filter(clave_envio=form.cleaned_data["clave_envio"], tipo=tipo).exists():
                    raise
            except Exception:
                for campo in guardados:
                    campo.delete(save=False)
                raise
            return redirect("pagina_web:confirmacion")
    return pagina(request, "formulario", titulo=titulo, form=form, oferta=oferta, config=config, tipo=tipo)


@require_safe
def confirmacion(request):
    return pagina(request, "confirmacion", titulo="Solicitud recibida")


@require_safe
def imagen(request, pk):
    visibles = Contenido.objects.filter(estado="publicado", activo=True)
    config = Configuracion.actual()
    visibles = visibles.exclude(tipo="clientes").filter(
        ~Q(tipo="proyectos") | Q(pk__in=Contenido.publicados("proyectos").values("pk"))
    ).filter(
        ~Q(tipo="ofertas") | Q(pk__in=Contenido.publicados("ofertas").values("pk"))
    ).exclude(Q(tipo="aplicaciones") & ~Q(slug="miltel"))
    if pk not in (config.logo_id, config.favicon_id) and not visibles.filter(Q(imagen_id=pk) | Q(galeria=pk)).exists():
        raise Http404
    recurso = get_object_or_404(Imagen, pk=pk)
    response = FileResponse(recurso.archivo.open("rb"), content_type="image/webp")
    response["Cache-Control"] = "public, max-age=300"
    return response


@require_safe
def robots(request):
    sitemap = request.build_absolute_uri(reverse("pagina_web:sitemap"))
    return HttpResponse(f"User-agent: *\nDisallow: /web/gestion/\nSitemap: {sitemap}\n", content_type="text/plain")


@require_safe
def sitemap(request):
    nombres = ("inicio", "nosotros", "servicios", "aplicaciones", "contacto", "cotizaciones", "ofertas", "privacidad")
    rutas = [reverse(f"pagina_web:{nombre}") for nombre in nombres]
    if Contenido.publicados("proyectos").exists():
        rutas.append(reverse("pagina_web:proyectos"))
    for tipo in ("servicios", "ofertas", "proyectos"):
        rutas.extend(reverse(f"pagina_web:detalle_{tipo}", args=[slug])
                     for slug in Contenido.publicados(tipo).values_list("slug", flat=True))
    return render(request, "pagina_web/sitemap.xml", {"urls": [request.build_absolute_uri(ruta) for ruta in rutas]}, content_type="application/xml")
