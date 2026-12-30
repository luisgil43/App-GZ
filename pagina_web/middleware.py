from django.http import HttpResponse
from django_ratelimit.core import is_ratelimited


class LimitesWebMiddleware:
    """Limita formularios públicos antes de que CSRF analice el cuerpo."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        ruta = request.path_info
        if request.method == "POST" and (
            ruta in {"/web/contacto/", "/web/cotizaciones/"}
            or (ruta.startswith("/web/trabaja-con-nosotros/") and ruta.endswith("/postular/"))
        ):
            try:
                tamano = int(request.META.get("CONTENT_LENGTH") or 0)
            except ValueError:
                return HttpResponse("Tamaño de solicitud inválido.", status=400)
            if tamano > 21 * 1024 ** 2:
                return HttpResponse("El archivo supera el límite de carga.", status=413)
            if is_ratelimited(request, group="pagina-web", key="ip", rate="8/m", method="POST", increment=True):
                return HttpResponse("Espera un momento antes de volver a enviar.", status=429)
        return self.get_response(request)
