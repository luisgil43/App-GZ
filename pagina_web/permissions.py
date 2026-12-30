from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.views.decorators.cache import never_cache


def puede_gestionar(usuario):
    return usuario.is_authenticated and (usuario.es_admin_general or usuario.es_facturacion)


def gestion_web(view):
    @never_cache
    @login_required
    @wraps(view)
    def autorizada(request, *args, **kwargs):
        if not puede_gestionar(request.user):
            raise PermissionDenied
        response = view(request, *args, **kwargs)
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response
    return autorizada
