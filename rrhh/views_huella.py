from io import BytesIO

from cryptography.fernet import Fernet, InvalidToken
from django.core.files.base import ContentFile
from django.http import Http404, HttpResponse
from botocore.exceptions import BotoCoreError, ClientError
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from PIL import Image, ImageOps

from usuarios.decoradores import rol_requerido

from .models import EntregaDocumentacionLaboral, RegistroHuellaLaboral


FINALIDAD = (
    "Incorporar la imagen de la huella registrada junto a la firma gráfica en el PDF de la "
    "liquidación que el trabajador revise y confirme expresamente, para su entrega y acreditación laboral."
)


class RegistroHuellaForm(forms.Form):
    respaldo = forms.ModelChoiceField(
        queryset=EntregaDocumentacionLaboral.objects.none(),
        label="Anexo de contrato o contrato con autorización de huella",
        empty_label="Selecciona el anexo o contrato firmado",
        help_text="Elige el documento firmado que autoriza expresamente el registro y uso de la huella en las liquidaciones.",
    )
    sistema_captura = forms.CharField(
        max_length=150, label="Sistema de captura utilizado",
        help_text="Ejemplo: impresión con tinta en oficina, digitalizada con escáner.",
    )
    destinatarios = forms.CharField(
        max_length=300, label="Destinatarios autorizados de los PDF",
        help_text="Ejemplo: el trabajador y el equipo de RR. HH. Indica los destinatarios que figuran en la autorización firmada.",
    )
    contacto_derechos = forms.EmailField(
        label="Contacto para ejercer derechos o revocar",
        help_text="Ejemplo: rrhh@empresa.cl. Usa la casilla que se informó al trabajador.",
    )
    vence_el = forms.DateField(
        label="Fecha límite de uso",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        help_text="Ejemplo: 31/12/2027. Selecciona la fecha futura acordada en la autorización.",
    )
    imagen = forms.FileField(
        label="Imagen de la huella (PNG o JPG)",
        widget=forms.ClearableFileInput(attrs={"accept": "image/png,image/jpeg"}),
        help_text="Ejemplo: huella-indice.png. Hasta 2 MB y 4 megapíxeles.",
    )
    confirmacion = forms.BooleanField(label=(
        "Verifiqué que el trabajador firmó la autorización específica, recibió copia y fue informado "
        "del sistema, finalidad, destinatarios, plazo y cómo ejercer sus derechos."
    ), help_text="Marca esta casilla después de revisar la autorización y confirmar que se entregó una copia.")

    def __init__(self, *args, trabajador, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vence_el"].widget.attrs["min"] = (timezone.localdate() + timezone.timedelta(days=1)).isoformat()
        self.fields["respaldo"].queryset = EntregaDocumentacionLaboral.objects.filter(
            trabajador=trabajador, origen__startswith="contrato:",
        )
        self.fields["respaldo"].label_from_instance = lambda entrega: f"{entrega.titulo} · Registro {entrega.pk}"

    def clean_vence_el(self):
        fecha = self.cleaned_data["vence_el"]
        if fecha <= timezone.localdate():
            raise forms.ValidationError("La fecha límite debe ser posterior a hoy.")
        return fecha

    def clean_imagen(self):
        archivo = self.cleaned_data["imagen"]
        if archivo.size > 2 * 1024 * 1024:
            raise forms.ValidationError("La imagen de la huella debe pesar como máximo 2 MB.")
        try:
            with Image.open(archivo) as imagen:
                if imagen.format not in {"PNG", "JPEG"} or imagen.width * imagen.height > 4_000_000:
                    raise ValueError
                salida = BytesIO()
                captura = ImageOps.exif_transpose(imagen).convert("RGBA")
                fondo = Image.new("RGBA", captura.size, "white")
                fondo.alpha_composite(captura)
                gris = fondo.convert("L")
                validar_contraste_huella(gris)
                gris.save(salida, format="PNG")
        except (OSError, ValueError, Image.DecompressionBombError):
            raise forms.ValidationError("Selecciona una imagen PNG o JPG válida de hasta 4 megapíxeles.")
        return salida.getvalue()


def validar_contraste_huella(imagen):
    oscuro, claro = imagen.getextrema()
    if claro - oscuro < 15:
        raise forms.ValidationError("La imagen no muestra una huella visible. Adjunta una captura con contraste.")


def leer_huella_laboral(registro):
    if registro.archivo_cifrado:
        with registro.archivo_cifrado.open("rb") as archivo:
            cifrado = archivo.read()
    else:
        cifrado = bytes(registro.imagen_cifrada)
    contenido = Fernet(settings.RRHH_HUELLA_CLAVE.encode("ascii")).decrypt(cifrado)
    with Image.open(BytesIO(contenido)) as imagen:
        validar_contraste_huella(imagen.convert("L"))
    return contenido


@login_required
@rol_requerido("admin", "rrhh")
@never_cache
@require_http_methods(["GET"])
def vista_previa_huella(request, trabajador_id):
    if not (settings.RRHH_REGISTRO_HUELLA_HABILITADO and settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA):
        raise Http404
    registro = get_object_or_404(
        RegistroHuellaLaboral, trabajador_id=trabajador_id,
        revocado_en__isnull=True, vence_el__gte=timezone.localdate(),
    )
    try:
        contenido = leer_huella_laboral(registro)
    except (forms.ValidationError, InvalidToken, OSError, ValueError, BotoCoreError, ClientError):
        raise Http404 from None
    return HttpResponse(contenido, content_type="image/png", headers={"X-Content-Type-Options": "nosniff"})


@login_required
@rol_requerido("admin", "rrhh")
@never_cache
@require_http_methods(["GET", "POST"])
def registrar_huella(request, trabajador_id):
    trabajador = get_object_or_404(get_user_model(), pk=trabajador_id)
    habilitado = settings.RRHH_REGISTRO_HUELLA_HABILITADO and settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA
    motivo = ""
    if not settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA:
        motivo = "La documentación laboral electrónica está desactivada en este entorno."
    elif not settings.RRHH_REGISTRO_HUELLA_HABILITADO:
        motivo = "El registro de huellas está desactivado en este entorno."
    registros = RegistroHuellaLaboral.objects.filter(trabajador=trabajador, revocado_en__isnull=True)
    activo = registros.defer("imagen_cifrada").first() if habilitado else None
    cifrador = None
    if habilitado:
        try:
            cifrador = Fernet(settings.RRHH_HUELLA_CLAVE.encode("ascii"))
        except (ValueError, TypeError):
            motivo = "El cifrado del registro de huellas aún no está configurado."
    form = None
    destino = reverse("rrhh:registrar_huella", args=[trabajador.pk])
    if (request.method == "POST" and habilitado and request.POST.get("accion") == "revocar"
            and request.POST.get("confirmo_revocacion") == "on"):
        with transaction.atomic():
            registro = registros.select_for_update().first()
            if registro:
                archivo = registro.archivo_cifrado
                registros.filter(pk=registro.pk).update(
                    imagen_cifrada=b"", archivo_cifrado="",
                    revocado_en=timezone.now(), revocado_por=request.user,
                )
                if archivo:
                    transaction.on_commit(lambda: archivo.delete(save=False), robust=True)
        if registro:
            messages.success(request, "Registro revocado y captura eliminada del registro activo.")
        return redirect(destino)

    if cifrador and activo is None:
        form = RegistroHuellaForm(request.POST or None, request.FILES or None, trabajador=trabajador)
        if request.method == "POST" and form.is_valid():
            datos = form.cleaned_data
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=trabajador.pk)
                if registros.exists():
                    messages.info(request, "El trabajador ya tiene un registro activo.")
                else:
                    registro = RegistroHuellaLaboral(
                        trabajador=trabajador, registrado_por=request.user,
                        respaldo=datos["respaldo"], imagen_cifrada=b"",
                        sistema_captura=datos["sistema_captura"], finalidad=FINALIDAD,
                        destinatarios=datos["destinatarios"], contacto_derechos=datos["contacto_derechos"],
                        vence_el=datos["vence_el"],
                    )
                    registro.archivo_cifrado.save(
                        "captura.enc", ContentFile(cifrador.encrypt(datos["imagen"])), save=False,
                    )
                    registro.save()
                    messages.success(request, "Huella registrada y cifrada.")
            return redirect(destino)

    return render(request, "rrhh/registrar_huella.html", {
        "trabajador": trabajador, "activo": activo, "form": form, "finalidad": FINALIDAD,
        "motivo": motivo, "volver_url": reverse("rrhh:listar_firmas"),
        "firma_url": reverse("rrhh:registrar_firma_admin", args=[trabajador.pk]),
    })
