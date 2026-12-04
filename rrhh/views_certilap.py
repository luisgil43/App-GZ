from tempfile import SpooledTemporaryFile
from zipfile import ZIP_STORED, ZipFile

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import FileResponse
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


def _respuesta_zip(documentos, periodo):
    salida = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    try:
        with ZipFile(salida, "w", compression=ZIP_STORED) as paquete:
            for nombre, pdf in documentos.items():
                paquete.writestr(nombre, pdf)
        salida.seek(0)
    except Exception:
        salida.close()
        raise
    respuesta = FileResponse(salida, as_attachment=True, filename=f"Certilap-{periodo}.zip")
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
    errores = []
    if request.method == "POST" and form.is_valid():
        mes = form.cleaned_data["mes"]
        anio = form.cleaned_data["anio"]
        documentos, errores = generar_documentos(mes, anio, list(form.cleaned_data["trabajadores"]))
        if documentos:
            return _respuesta_zip(documentos, f"{anio}-{mes:02d}")

    return render(request, "rrhh/certilap.html", {"form": form, "errores": errores})
