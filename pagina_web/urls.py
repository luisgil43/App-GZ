from django.urls import path

from . import administracion as a, publica as p

app_name = "pagina_web"
urlpatterns = [
    path("", p.inicio, name="inicio"),
    path("aplicaciones/", p.aplicaciones, name="aplicaciones"),
    path("contacto/", p.solicitar, {"tipo": "contacto"}, name="contacto"),
    path("cotizaciones/", p.solicitar, {"tipo": "cotizaciones"}, name="cotizaciones"),
    path("trabaja-con-nosotros/postular/", p.solicitar, {"tipo": "postulacion"}, name="postular"),
    path("trabaja-con-nosotros/<slug:slug>/postular/", p.solicitar, {"tipo": "postulacion"}, name="postular_oferta"),
    path("solicitud-recibida/", p.confirmacion, name="confirmacion"),
    path("imagenes/<int:pk>/", p.imagen, name="imagen"),
    path("robots.txt", p.robots, name="robots"),
    path("sitemap.xml", p.sitemap, name="sitemap"),
    path("gestion/", a.dashboard, name="dashboard"),
    path("gestion/analitica/", a.dashboard, {"analitica": True}, name="analitica"),
    path("gestion/configuracion/", a.editar, {"modulo": "configuracion"}, name="configuracion"),
    path("gestion/adjuntos/<int:pk>/", a.descargar, name="descargar"),
    path("gestion/imagenes/<int:pk>/", a.imagen_gestion, name="imagen_gestion"),
    path("gestion/previa/<int:pk>/", a.previa, name="previa"),
    path("gestion/avisos/<int:pk>/reintentar/", a.reintentar, name="reintentar"),
    path("gestion/<slug:modulo>/exportar/", a.exportar, name="exportar"),
    path("gestion/<slug:modulo>/nuevo/", a.editar, name="crear"),
    path("gestion/<slug:modulo>/<int:pk>/", a.editar, name="editar"),
    path("gestion/<slug:modulo>/<int:pk>/eliminar/", a.eliminar, name="eliminar"),
    path("gestion/<slug:modulo>/", a.listado, name="gestion_lista"),
]
for segmento, tipo in (
    ("nosotros", "nosotros"), ("servicios", "servicios"), ("proyectos", "proyectos"),
    ("trabaja-con-nosotros", "ofertas"), ("privacidad", "privacidad"),
):
    urlpatterns.append(path(f"{segmento}/", p.listado, {"tipo": tipo}, name=tipo))
    if tipo in {"servicios", "ofertas", "proyectos"}:
        urlpatterns.append(path(f"{segmento}/<slug:slug>/", p.listado, {"tipo": tipo}, name=f"detalle_{tipo}"))
