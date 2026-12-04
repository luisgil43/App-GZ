from django import forms
from django.contrib.auth import get_user_model
from django.urls import reverse_lazy
from django_select2.forms import ModelSelect2Widget

from .models import Liquidacion

User = get_user_model()


class UsuarioSelectWidget(ModelSelect2Widget):
    model = User
    search_fields = [
        "identidad__icontains",
        "first_name__icontains",
        "last_name__icontains",
    ]

    def get_url(self):
        return reverse_lazy('liquidaciones:usuario-autocomplete')

    def label_from_instance(self, obj):
        return f"{obj.identidad} - {obj.first_name} {obj.last_name}"


class LiquidacionForm(forms.ModelForm):
    tecnico = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        widget=forms.Select(
            attrs={
                'class': 'w-full rounded-xl border-gray-300 px-4 py-2 shadow-sm focus:ring-2 focus:ring-green-500'
            }
        ),
        label="Técnicos"
    )

    class Meta:
        model = Liquidacion
        fields = '__all__'
        widgets = {
            'mes': forms.TextInput(attrs={
                'class': 'w-full border-gray-300 rounded-xl px-4 py-2 shadow-sm focus:ring-2 focus:ring-green-500',
                'placeholder': 'Ej. Número de Mes'
            }),
            'año': forms.TextInput(attrs={
                'class': 'w-full border-gray-300 rounded-xl px-4 py-2 shadow-sm focus:ring-2 focus:ring-green-500',
                'placeholder': 'Ej. 2025'
            }),

            'archivo_pdf_liquidacion': forms.ClearableFileInput(attrs={
                'class': 'block w-full text-sm text-gray-600 file:mr-4 file:py-2 file:px-4 file:rounded-lg file:border-0 file:text-sm file:font-semibold file:bg-green-50 file:text-green-700 hover:file:bg-green-100',
                'accept': 'application/pdf',
                'required': True
            }),
            'pdf_firmado': forms.ClearableFileInput(attrs={
                'class': 'block w-full text-sm text-gray-600 file:mr-4 file:py-2 file:px-4 file:rounded-lg file:border-0 file:text-sm file:font-semibold file:bg-indigo-50 file:text-indigo-700 hover:file:bg-indigo-100',
                'accept': 'application/pdf'
            }),
            'fecha_firma': forms.DateTimeInput(attrs={
                'type': 'datetime-local',
                'class': 'w-full border-gray-300 rounded-xl px-4 py-2 shadow-sm focus:ring-2 focus:ring-green-500'
            }),
            'firmada': forms.CheckboxInput(attrs={
                'class': 'h-5 w-5 text-green-600'
            }),
        }

    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop('request', None)
        super().__init__(*args, **kwargs)

    def clean_tecnico(self):
        tecnico = self.cleaned_data.get('tecnico')
        if self.request:
            usuario = self.request.user
            if hasattr(usuario, 'tecnico') and tecnico != usuario.tecnico:
                raise forms.ValidationError(
                    "No puedes crear liquidación para otro técnico.")
        return tecnico

    def clean_archivo_pdf_liquidacion(self):
        archivo = self.cleaned_data.get('archivo_pdf_liquidacion')

        if not archivo:
            raise forms.ValidationError("Debes adjuntar un archivo PDF.")

        if not archivo.name.lower().endswith('.pdf'):
            raise forms.ValidationError("El archivo debe tener extensión .pdf")

        if archivo.content_type != 'application/pdf':
            raise forms.ValidationError("El archivo debe ser un PDF válido.")

        return archivo

    def clean_mes(self):
        mes = self.cleaned_data.get('mes')
        try:
            mes_int = int(mes)
        except (ValueError, TypeError):
            raise forms.ValidationError(
                "El mes debe ser un número del 1 al 12.")
        if mes_int < 1 or mes_int > 12:
            raise forms.ValidationError("El mes debe estar entre 1 y 12.")
        return mes_int


class CargaMasivaLiquidacionesForm(forms.Form):
    """
    Formulario sin campos de archivo.
    Los PDFs se toman directamente desde request.FILES en la vista.
    Lo usamos solo para poder mostrar errores (non_field_errors).
    """
    # Si más adelante quieres opciones (ej: modo por defecto), se agregan aquí.
    pass

class RectificarLiquidacionForm(forms.Form):
    version = forms.CharField(widget=forms.HiddenInput)
    archivo = forms.FileField(label="PDF corregido")
    motivo = forms.CharField(label="Motivo de la rectificación", max_length=500, widget=forms.Textarea(attrs={"rows": 3}))

    def clean_archivo(self):
        import fitz
        from rrhh.entrega_documental import MAX_BYTES_CORREO

        archivo = self.cleaned_data["archivo"]
        if archivo.size > MAX_BYTES_CORREO:
            raise forms.ValidationError("El PDF supera los 15 MB.")
        try:
            with fitz.open(stream=archivo.read(), filetype="pdf") as documento:
                if not documento.is_pdf or documento.needs_pass or not documento.page_count:
                    raise ValueError
        except (ValueError, RuntimeError):
            raise forms.ValidationError("Adjunta un PDF válido, sin contraseña.") from None
        archivo.seek(0)
        return archivo
