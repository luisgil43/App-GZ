from uuid import uuid4

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from usuarios.decoradores import rol_requerido

from .certilap import MESES, generar_documentos


class CertilapForm(forms.Form):
    mes = forms.TypedChoiceField(
        choices=[(numero, nombre.capitalize()) for numero, nombre in enumerate(MESES) if numero],
        coerce=int,
    )
    anio = forms.IntegerField(label="Año", min_value=2000, max_value=2100)
    trabajadores = forms.ModelMultipleChoiceField(
        queryset=get_user_model().objects.none(), widget=forms.CheckboxSelectMultiple,
    )
    confirmar = forms.BooleanField(
        label=(
            "Confirmo que, en el período seleccionado, la empresa no tuvo trabajadores "
            "prestando servicios de forma permanente y exclusiva para SITES Chile S.A. "
            "y que cuento con autorización del representante legal para usar su firma en esta declaración. "
            "Confirmo también que cuento con autorización para compartir con Certilap las huellas que incluya el paquete."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["trabajadores"].queryset = get_user_model().objects.filter(
            Q(roles__nombre="usuario") | Q(liquidacion__isnull=False),
            is_active=True,
        ).distinct().order_by("first_name", "last_name", "pk")
        for campo in ("mes", "anio"):
            self.fields[campo].widget.attrs["class"] = "block w-full rounded-xl border border-slate-300 bg-white px-3 py-2"


def _respuesta_documentos(documentos):
    separador = uuid4().hex

    def partes():
        for nombre, pdf in documentos.items():
            yield (
                f'--{separador}\r\nContent-Disposition: form-data; name="documentos"; filename="{nombre}"\r\n'
                'Content-Type: application/pdf\r\n\r\n'
            ).encode("ascii")
            yield pdf
            yield b"\r\n"
        yield f"--{separador}--\r\n".encode("ascii")

    respuesta = StreamingHttpResponse(partes(), content_type=f"multipart/form-data; boundary={separador}")
    respuesta["Cache-Control"] = "private, no-store"
    return respuesta


@login_required
@rol_requerido("admin", "rrhh")
@require_http_methods(["GET", "POST"])
def certilap(request):
    hoy = timezone.localdate()
    form = CertilapForm(
        request.POST if request.method == "POST" else None,
        initial={"mes": hoy.month, "anio": hoy.year},
    )
    if request.method == "POST":
        if not form.is_valid():
            errores = [
                f"{form[campo].label}: {mensaje}" if campo != "__all__" else mensaje
                for campo, mensajes in form.errors.items() for mensaje in mensajes
            ]
        else:
            documentos, errores = generar_documentos(
                form.cleaned_data["mes"], form.cleaned_data["anio"], list(form.cleaned_data["trabajadores"]),
            )
            if documentos:
                return _respuesta_documentos(documentos)
        return JsonResponse({"errores": errores}, status=400, headers={"Cache-Control": "private, no-store"})

    return render(request, "rrhh/certilap.html", {"form": form})
