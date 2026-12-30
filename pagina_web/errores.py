from django.shortcuts import render
from django.views.defaults import page_not_found, server_error

from usuarios.views import csrf_error_view

from .models import Configuracion


def no_encontrado(request, exception):
    if not request.path_info.startswith("/web/"):
        return page_not_found(request, exception)
    return render(request, "pagina_web/error.html", {
        "titulo": "Página no encontrada", "config": Configuracion(),
        "mensaje": "El enlace puede haber cambiado o la publicación ya no está disponible.",
    }, status=404)


def error_servidor(request):
    if not request.path_info.startswith("/web/"):
        return server_error(request)
    return render(request, "pagina_web/error.html", {
        "titulo": "Servicio temporalmente no disponible", "config": Configuracion(),
        "mensaje": "Vuelve a intentarlo en unos minutos.",
    }, status=500)


def csrf(request, reason=""):
    if not request.path_info.startswith("/web/"):
        return csrf_error_view(request, reason=reason)
    return render(request, "pagina_web/error.html", {
        "titulo": "No se pudo verificar el formulario", "config": Configuracion(),
        "mensaje": "Vuelve a abrir la página y envía el formulario nuevamente.",
    }, status=403)
