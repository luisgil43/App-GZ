import io
from pathlib import Path
from urllib.parse import urlsplit
import zipfile
from xml.etree import ElementTree

from django import forms
from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

from .models import Configuracion, Contenido, Imagen, Solicitud


def imagen_web(archivo):
    try:
        with Image.open(archivo) as original:
            if original.format not in {"JPEG", "PNG", "WEBP"} or original.width * original.height > 32_000_000:
                raise forms.ValidationError("Usa una imagen JPG, PNG o WebP de hasta 32 megapíxeles.")
            imagen = ImageOps.exif_transpose(original).convert("RGBA")
            imagen.thumbnail((1920, 1920))
            buffer = io.BytesIO()
            imagen.save(buffer, "WEBP", quality=83)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise forms.ValidationError("El archivo no contiene una imagen válida.")
    return ContentFile(buffer.getvalue(), name="imagen.webp")


def validar_adjunto(archivo, tipo, max_mb):
    if archivo.size > min(max_mb, 20) * 1024 ** 2:
        raise forms.ValidationError("El archivo supera el límite de tamaño.")
    ext = Path(archivo.name).suffix.lower()
    inicio = archivo.read(8)
    archivo.seek(0)
    if ext == ".pdf" and inicio.startswith(b"%PDF-"):
        import pymupdf
        try:
            with pymupdf.open(stream=archivo.read(), filetype="pdf") as pdf:
                if pdf.page_count and not pdf.is_encrypted and not pdf.embfile_count():
                    return
        except (ValueError, RuntimeError):
            pass
        finally:
            archivo.seek(0)
    if ext == ".docx" and inicio.startswith(b"PK"):
        try:
            with zipfile.ZipFile(archivo) as doc:
                entries = doc.infolist()
                if (
                    len(entries) <= 500
                    and sum(entry.file_size for entry in entries) <= 50 * 1024 ** 2
                    and all(not entry.filename.startswith("/") and ".." not in entry.filename.split("/") for entry in entries)
                    and "[Content_Types].xml" in doc.namelist()
                    and "word/document.xml" in doc.namelist()
                    and not any("vbaproject" in entry.filename.lower() or entry.filename.startswith("word/embeddings/") for entry in entries)
                ):
                    tipos = doc.read("[Content_Types].xml")
                    documento = doc.read("word/document.xml")
                    if any(b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper() for xml in (tipos, documento)):
                        raise forms.ValidationError("El documento contiene definiciones XML no admitidas.")
                    raiz_tipos = ElementTree.fromstring(tipos)
                    raiz_documento = ElementTree.fromstring(documento)
                    tipo_docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
                    if raiz_documento.tag in {
                        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document",
                        "{http://purl.oclc.org/ooxml/wordprocessingml/main}document",
                    } and any(
                        elemento.get("PartName") == "/word/document.xml" and elemento.get("ContentType") == tipo_docx
                        for elemento in raiz_tipos
                    ):
                        return
        except (zipfile.BadZipFile, OSError, ElementTree.ParseError, RuntimeError):
            pass
        finally:
            archivo.seek(0)
    if tipo == "cotizaciones" and ext in {".jpg", ".jpeg", ".png", ".webp"}:
        return imagen_web(archivo)
    raise forms.ValidationError("Formato o contenido inválido. Usa PDF o DOCX válidos, o una imagen para cotizaciones.")


class AdjuntosWidget(forms.ClearableFileInput):
    allow_multiple_selected = True


class AdjuntosField(forms.FileField):
    widget = AdjuntosWidget

    def clean(self, data, initial=None):
        if not data:
            return []
        archivos = data if isinstance(data, (list, tuple)) else [data]
        if len(archivos) > 5:
            raise forms.ValidationError("Puedes adjuntar hasta cinco documentos.")
        return [super(AdjuntosField, self).clean(archivo, initial) for archivo in archivos]


class SolicitudForm(forms.ModelForm):
    CAMPOS = {
        "contacto": "nombre empresa correo telefono servicios ubicacion mensaje",
        "cotizaciones": "nombre empresa rut cargo correo telefono servicios region comuna ubicacion mensaje fecha_inicio",
        "postulacion": "nombre correo telefono region comuna especialidad experiencia disponibilidad cargo mensaje",
    }
    EJEMPLOS = {
        "nombre": "Ej. Camila Pérez",
        "empresa": "Ej. Constructora Andina SpA",
        "rut": "Ej. 12.345.678-5",
        "correo": "Ej. nombre@empresa.cl",
        "telefono": "Ej. +56 9 1234 5678",
        "region": "Ej. Región de Antofagasta",
        "comuna": "Ej. Calama",
        "ubicacion": "Ej. Sector industrial, a 5 km de Calama",
        "especialidad": "Ej. Redes de fibra óptica",
        "experiencia": "Ej. 2",
        "disponibilidad": "Ej. Inmediata o desde el 15 de marzo",
    }
    EJEMPLOS_POR_TIPO = {
        "cotizaciones": {
            "cargo": "Ej. Jefa de proyectos",
            "mensaje": "Ej. Necesitamos inspeccionar una torre y recibir un informe técnico.",
        },
        "postulacion": {
            "cargo": "Ej. Técnico de telecomunicaciones",
            "mensaje": "Ej. Tengo experiencia en terreno y disponibilidad para viajar.",
        },
    }
    sitio_web = forms.CharField(required=False, widget=forms.HiddenInput)
    clave_envio = forms.UUIDField(widget=forms.HiddenInput)
    consentimiento = forms.BooleanField(label="Acepto el tratamiento de mis datos según la política de privacidad")
    adjunto = forms.FileField(required=False, label="Documento adjunto")

    class Meta:
        model = Solicitud
        fields = "nombre empresa rut cargo correo telefono motivo asunto mensaje servicios region comuna ubicacion fecha_inicio especialidad experiencia disponibilidad consentimiento clave_envio".split()
        widgets = {
            "fecha_inicio": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "mensaje": forms.Textarea(attrs={"rows": 4}),
            "experiencia": forms.TextInput(attrs={"inputmode": "numeric", "pattern": "[0-9]+"}),
            "telefono": forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"}),
        }

    def __init__(self, *args, tipo, config, **kwargs):
        super().__init__(*args, **kwargs)
        self.tipo = tipo
        self.config = config
        campos = self.CAMPOS[tipo].split()
        self.fields = {key: self.fields[key] for key in campos + ["adjunto", "consentimiento", "sitio_web", "clave_envio"]}
        for key in set(campos) - {"cargo", "rut", "fecha_inicio", "mensaje"}:
            self.fields[key].required = True
        if tipo != "postulacion":
            self.fields["mensaje"].required = True
        if tipo == "contacto":
            self.fields.pop("adjunto")
            for campo in ("servicios", "ubicacion"):
                self.fields[campo].required = False
        elif tipo == "postulacion":
            self.fields["adjunto"].required = True
            self.fields["adjunto"].label = "Currículum (PDF o DOCX)"
            self.fields["cargo"].required = True
        else:
            self.fields["adjunto"] = AdjuntosField(required=False, label="Documentación técnica (hasta cinco archivos)")

        if "servicios" in self.fields:
            self.fields["servicios"].queryset = Contenido.publicados("servicios").filter(linea_comercial=True)
            self.fields["servicios"].label = "Servicios de interés"
            self.fields["servicios"].widget = forms.CheckboxSelectMultiple(
                choices=self.fields["servicios"].choices
            )

        if tipo in self.EJEMPLOS_POR_TIPO:
            ejemplos = {**self.EJEMPLOS, **self.EJEMPLOS_POR_TIPO[tipo]}
            for campo, ejemplo in ejemplos.items():
                if campo in self.fields:
                    self.fields[campo].widget.attrs["placeholder"] = ejemplo
            self.fields["nombre"].label = "Nombre y apellido"
            self.fields["telefono"].label = "Teléfono de contacto"
            self.fields["telefono"].help_text = "Incluye el código de país, como +56 para Chile."
            self.fields["adjunto"].help_text = f"Límite total de carga: {config.max_mb} MB."
            if tipo == "postulacion":
                self.fields["cargo"].label = "Cargo de interés"
                self.fields["region"].label = "Región de residencia"
                self.fields["mensaje"].label = "Mensaje adicional (opcional)"
                self.fields["experiencia"].label = "Años de experiencia"
                self.fields["experiencia"].help_text = "Ingresa un número entero de años. Escribe 0 si tienes menos de un año."
                self.fields["experiencia"].error_messages["invalid"] = "Ingresa los años de experiencia como un número entero."
                self.fields["adjunto"].widget.attrs["accept"] = ".pdf,.docx"
            else:
                self.fields["rut"].label = "RUT de la empresa (opcional)"
                self.fields["cargo"].label = "Tu cargo en la empresa (opcional)"
                self.fields["ubicacion"].label = "Ubicación del proyecto"
                self.fields["fecha_inicio"].label = "Fecha estimada de inicio (opcional)"
                self.fields["fecha_inicio"].help_text = "Selecciona una fecha en el calendario si ya tienes una estimación."
                self.fields["servicios"].help_text = "Puedes seleccionar todos los servicios que necesites."
                self.fields["mensaje"].label = "Descripción del requerimiento"
                self.fields["adjunto"].help_text += " Formatos: PDF, DOCX, JPG, PNG o WebP."
                self.fields["adjunto"].widget.attrs["accept"] = ".pdf,.docx,.jpg,.jpeg,.png,.webp"

    def clean_adjunto(self):
        archivo = self.cleaned_data.get("adjunto")
        archivos = archivo if isinstance(archivo, list) else [archivo] if archivo else []
        if sum(item.size for item in archivos) > self.config.max_mb * 1024 ** 2:
            raise forms.ValidationError("Los archivos juntos superan el límite de carga.")
        return [validar_adjunto(item, self.tipo, self.config.max_mb) or item for item in archivos]

    def clean_sitio_web(self):
        if self.cleaned_data["sitio_web"]:
            raise forms.ValidationError("No se pudo enviar el formulario.")


class ImagenForm(forms.ModelForm):
    class Meta:
        model = Imagen
        fields = ("titulo", "categoria", "alt", "archivo")

    def clean_archivo(self):
        archivo = self.cleaned_data["archivo"]
        if "archivo" in self.changed_data and hasattr(archivo, "content_type"):
            if archivo.size > 20 * 1024 ** 2:
                raise forms.ValidationError("La imagen supera los 20 MB.")
            return imagen_web(archivo)
        return archivo


class ConfiguracionForm(forms.ModelForm):
    class Meta:
        model = Configuracion
        exclude = ("mostrar_proyectos", "mostrar_clientes")

    def clean_destinatarios(self):
        from django.core.validators import validate_email
        correos = self.cleaned_data["destinatarios"].replace(",", " ").split()
        for correo in correos:
            validate_email(correo)
        if not 1 <= len(correos) <= 10:
            raise forms.ValidationError("Indica entre uno y diez destinatarios.")
        return "\n".join(dict.fromkeys(correos))

    def clean_app_google_play(self):
        enlace = self.cleaned_data["app_google_play"]
        if enlace:
            url = urlsplit(enlace)
            if url.scheme != "https" or url.netloc != "play.google.com" or url.path != "/store/apps/details":
                raise forms.ValidationError("Ingresa el enlace oficial de la ficha en Google Play.")
        return enlace

    def clean_app_app_store(self):
        enlace = self.cleaned_data["app_app_store"]
        if enlace:
            url = urlsplit(enlace)
            if url.scheme != "https" or url.netloc != "apps.apple.com" or "/app/" not in url.path:
                raise forms.ValidationError("Ingresa el enlace oficial de la ficha en App Store.")
        return enlace

    def clean_max_mb(self):
        limite = self.cleaned_data["max_mb"]
        if not 1 <= limite <= 20:
            raise forms.ValidationError("El límite debe estar entre 1 y 20 MB.")
        return limite
