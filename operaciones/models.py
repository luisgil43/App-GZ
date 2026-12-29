# models_operaciones

import os
import re
import unicodedata
from hashlib import sha256
from decimal import Decimal
from uuid import uuid4

from django.conf import settings
from django.core.validators import FileExtensionValidator
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

from operaciones.storage_backends import GZWasabiStorage
from usuarios.models import CustomUser


def _yyyy_mm(dt=None) -> str:
    """
    Devuelve 'YYYY-MM' (ej: '2025-12') usando hora local.
    """
    if dt is None:
        return timezone.localdate().strftime("%Y-%m")

    # si viene datetime, lo pasamos a localdate
    try:
        return timezone.localtime(dt).date().strftime("%Y-%m")
    except Exception:
        # si viene date directamente
        return dt.strftime("%Y-%m")

# === Storage Wasabi (GZ Services) ===
_gz_storage = GZWasabiStorage()


# ===== Utilidades de nombres/rutas =====
def _slug(texto: str) -> str:
    return slugify((texto or "").strip(), allow_unicode=True)


def _safe_filename(texto: str) -> str:
    """
    Limpia el nombre para filesystem/URL.
    Permite letras, números, espacios, guiones, guiones bajos, puntos y paréntesis.
    """
    t = (texto or "").strip()
    return re.sub(r'[^\w\s\-\.\(\)]', '', t)


def _site_name_for(servicio) -> str:
    """Busca el nombre del sitio por id_claro o id_new en SitioMovil."""
    try:
        sm = None

        # Primero por ID CLARO
        id_claro = getattr(servicio, "id_claro", None)
        if id_claro:
            sm = SitioMovil.objects.filter(id_claro=id_claro).first()

        # Si no lo encuentra y tenemos id_new, probamos por ID Sites NEW
        if not sm:
            id_new = getattr(servicio, "id_new", None)
            if id_new:
                sm = SitioMovil.objects.filter(id_sites_new=id_new).first()

        if sm and sm.nombre:
            return sm.nombre.strip()
    except Exception:
        pass
    return "SinNombre"


def _excel_filename(servicio) -> str:
    """
    Nombre exacto del reporte final:
    "<id_claro>_<Nombre del Sitio> - Mantencion Correctiva.xlsx"
    Si falta id_claro, usa DU con padding.
    """
    id_txt = servicio.id_claro or f"DU{str(servicio.du).zfill(8)}"
    nombre = _site_name_for(servicio)
    return f"{_safe_filename(id_txt)}_{_safe_filename(nombre)} - Mantencion Correctiva.xlsx"


def _pdf_filename(servicio, documento_compra: str) -> str:
    """
    "Acta Aceptacion (<doc_compra>)_(<id_claro>) Grupo GZS Services.pdf"
    """
    id_txt = servicio.id_claro or f"DU{str(servicio.du).zfill(8)}"
    return (
        f"Acta Aceptacion ({_safe_filename(documento_compra)})_"
        f"({_safe_filename(id_txt)}) Grupo GZS Services.pdf"
    )


def _du_base_folder(servicio) -> str:
    """
    Carpeta base COMÚN para todo lo del DU (evidencias, reporte, acta):
    operaciones/reporte_fotografico/<AÑO>/DU########
    """
    year = timezone.now().strftime("%Y")
    du_txt = f"DU{str(servicio.du).zfill(8)}"
    return f"operaciones/reporte_fotografico/{year}/{du_txt}"


def upload_to_evidencia(instance, filename: str) -> str:
    """
    Guarda evidencias en:
    operaciones/reporte_fotografico/<AÑO>/DU<########>/<Técnico Nombre>/Evidencias/<archivo>
    """
    try:
        servicio = instance.tecnico_sesion.sesion.servicio
        base = _du_base_folder(servicio)
    except Exception:
        # Fallbacks por si algo no está cargado aún
        base = f"operaciones/reporte_fotografico/{timezone.now().strftime('%Y')}/DU00000000"

    # Nombre del técnico legible, saneado
    try:
        tecnico = instance.tecnico_sesion.tecnico
        tecnico_name = tecnico.get_full_name() or tecnico.username or "Tecnico"
    except Exception:
        tecnico_name = "Tecnico"
    tecnico_name = _safe_filename(tecnico_name)

    # La cámara reutiliza el nombre captura.jpg. Cada evidencia necesita su propia clave en Wasabi.
    fname = f"{uuid4().hex}_{_safe_filename(filename)}"

    return f"{base}/{tecnico_name}/Evidencias/{fname}"


def upload_to_reporte(servicio, filename: str) -> str:
    """
    Reporte fotográfico (Excel) en la MISMA base del DU, carpeta Documentos.
    """
    base = _du_base_folder(servicio)
    return f"{base}/Documentos/{_excel_filename(servicio)}"


def upload_to_acta(servicio, documento_compra: str) -> str:
    """
    Acta (PDF) en la MISMA base del DU, carpeta Documentos.
    """
    base = _du_base_folder(servicio)
    return f"{base}/Documentos/{_pdf_filename(servicio, documento_compra)}"


def upload_to_reporte_field(instance, filename: str) -> str:
    # instance es ServicioCotizado
    return upload_to_reporte(instance, filename)


def upload_to_acta_field(instance, filename: str) -> str:
    """
    El generador de PDF calculará el nombre final con documento_compra y lo pasará
    como filename; aquí solo aseguramos la carpeta dentro del DU.
    """
    base = _du_base_folder(instance)
    return f"{base}/Documentos/{_safe_filename(filename)}"


# ===== Modelos =====

class IngenieroCampoSitio(models.Model):
    nombre = models.CharField(max_length=200)
    telefono = models.CharField(max_length=50)

    class Meta:
        ordering = ["nombre", "pk"]
        verbose_name = "IC"
        verbose_name_plural = "IC"

    def __str__(self):
        return f"{self.nombre} · {self.telefono}"


class OficinaRetiroLlaves(models.Model):
    nombre = models.CharField(max_length=200)
    direccion = models.CharField(max_length=500)

    class Meta:
        ordering = ["nombre", "pk"]
        verbose_name = "Oficina de retiro de llaves"
        verbose_name_plural = "Oficinas de retiro de llaves"

    def __str__(self):
        return f"{self.nombre} · {self.direccion}"


class SitioMovil(models.Model):
    ic = models.ForeignKey(
        "operaciones.IngenieroCampoSitio",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="sitios",
    )
    oficina_retiro_llaves = models.ForeignKey(
        "operaciones.OficinaRetiroLlaves",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="sitios",
    )

    @property
    def ic_nombre(self):
        return self.ic.nombre if self.ic_id else ""

    @property
    def ic_telefono(self):
        return self.ic.telefono if self.ic_id else ""

    @property
    def oficina_nombre(self):
        if self.oficina_retiro_llaves_id:
            return self.oficina_retiro_llaves.nombre
        return ""

    @property
    def oficina_direccion(self):
        if self.oficina_retiro_llaves_id:
            return self.oficina_retiro_llaves.direccion
        return ""


    id_sites = models.CharField(max_length=100, unique=True)
    id_claro = models.CharField(max_length=100, blank=True, null=True)
    id_sites_new = models.CharField(max_length=100, blank=True, null=True)
    region = models.CharField(max_length=100, blank=True, null=True)
    nombre = models.CharField(max_length=255, blank=True, null=True)
    direccion = models.CharField(max_length=255, blank=True, null=True)

    latitud = models.FloatField(blank=True, null=True)
    longitud = models.FloatField(blank=True, null=True)

    comuna = models.CharField(max_length=100, blank=True, null=True)
    tipo_construccion = models.CharField(max_length=100, blank=True, null=True)
    altura = models.CharField(max_length=100, blank=True, null=True)

    # NUEVO
    tipo_zona = models.CharField(max_length=100, blank=True, null=True)

    candado_bt = models.CharField(max_length=100, blank=True, null=True)
    condiciones_acceso = models.TextField(blank=True, null=True)
    claves = models.TextField(blank=True, null=True)
    llaves = models.TextField(blank=True, null=True)
    cantidad_llaves = models.CharField(max_length=255, blank=True, null=True)
    observaciones_generales = models.TextField(blank=True, null=True)
    zonas_conflictivas = models.TextField(blank=True, null=True)
    alarmas = models.TextField(blank=True, null=True)
    guardias = models.TextField(blank=True, null=True)

    # Advertencia visual independiente de los bloqueos operacionales.
    bitacora_alarma_activa = models.BooleanField(default=False)
    bitacora_alarma_activada_en = models.DateTimeField(
        null=True,
        blank=True,
    )
    bitacora_alarma_fecha_salida = models.DateField(
        null=True,
        blank=True,
    )

    # Los dejamos por compatibilidad con información anterior.
    nivel = models.IntegerField(blank=True, null=True)
    descripcion = models.TextField(blank=True, null=True)

    def __str__(self):
        return self.nombre or self.id_sites


class SitiosTablaMetadata(models.Model):
    """
    Mantiene información global de la última modificación
    realizada sobre la tabla maestra de sitios.
    """

    ultima_actualizacion = models.DateTimeField(
        null=True,
        blank=True,
    )

    actualizado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="actualizaciones_tabla_sitios",
    )

    class Meta:
        verbose_name = "Metadata tabla de sitios"
        verbose_name_plural = "Metadata tabla de sitios"

    def __str__(self):
        if self.ultima_actualizacion:
            return f"Sitios actualizados {self.ultima_actualizacion}"
        return "Metadata tabla de sitios"


class ServicioCotizado(models.Model):
    permitir_archivos_evidencias = models.BooleanField(
        default=False,
        editable=False,
        verbose_name="Permitir archivos de evidencias",
        help_text="Habilita la galería para los técnicos de este servicio.",
    )

    ESTADOS = [
        ("cotizado", "Cotizado"),
        ("aprobado_pendiente", "Aprobada, pendiente por asignar"),
        ("asignado", "Asignado"),
        ("en_progreso", "En progreso"),
        ("en_revision_supervisor", "En revision supervisor"),
        ("rechazado_supervisor", "Rechazado por supervisor"),
        ("aprobado_supervisor", "Aprobado por supervisor"),
    ]

    du = models.CharField(max_length=20, blank=True, unique=True)
    id_claro = models.CharField(max_length=100, blank=True, null=True)
    sitio_planificado = models.ForeignKey(
        "planificacion.SitioPlanificado",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="servicios_operacionales",
        db_index=True,
        help_text=(
            "Asignación mensual concreta a la que pertenece "
            "este servicio operacional. Permite distinguir "
            "ejecuciones históricas repetidas del mismo sitio."
        ),
    )
    region = models.CharField(max_length=100, blank=True, null=True)
    mes_produccion = models.CharField(max_length=20)
    id_new = models.CharField(max_length=100, blank=True, null=True)
    detalle_tarea = models.TextField()
    monto_cotizado = models.DecimalField(max_digits=12, decimal_places=2)
    monto_mmoo = models.DecimalField(
        max_digits=12, decimal_places=2, blank=True, null=True
    )

    # ============================================================
    # PROYECTO, ACTIVIDAD Y MODALIDAD DE PAGO
    # ============================================================
    # Campos opcionales para conservar compatibilidad con
    # todas las cotizaciones y producciones existentes.
    # ============================================================

    @property
    def nombre_coordinador(self):
        linea = getattr(self, "coordinacion", None)
        if linea:
            persona = linea.coordinador
            nombre = persona.first_name.split()[:1]
            apellido = persona.last_name.split()[:1]
            return " ".join(nombre + apellido) or persona.username
        return "Sin coordinador"

    proyecto = models.ForeignKey(
        "facturacion.Proyecto",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="servicios_operacionales",
    )

    actividad = models.ForeignKey(
        "operaciones.ActividadProyecto",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="servicios_cotizados",
    )

    monto_mmoo_cotizacion = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="MMOO original indicada en la cotización.",
    )

    MODALIDADES_PAGO = [
        ("tarifa_actividad", "Tarifa por actividad"),
        ("mmoo_cotizacion", "Usar MMOO de cotización"),
    ]

    modalidad_pago_tecnicos = models.CharField(
        max_length=30,
        choices=MODALIDADES_PAGO,
        null=True,
        blank=True,
        default=None,
        help_text=(
            "NULL conserva el comportamiento anterior. "
            "Los nuevos servicios utilizarán una modalidad explícita."
        ),
    )

    estado = models.CharField(max_length=50, choices=ESTADOS, default="cotizado")

    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="servicios_creados",
    )

    fecha_creacion = models.DateTimeField(auto_now_add=True)

    trabajadores_asignados = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="servicios_asignados",
        limit_choices_to={"rol": "usuario"},
        verbose_name="Técnicos asignados",
    )

    pm_aprueba = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cotizaciones_aprobadas_pm",
        verbose_name="Aprobado por PM",
    )

    tecnico_aceptado = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="servicios_aceptados_tecnico",
        verbose_name="Aceptado por técnico",
    )

    tecnico_finalizo = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="servicios_finalizados_tecnico",
        verbose_name="Finalizado por técnico",
    )

    supervisor_aprobo = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="servicios_aprobados_supervisor",
        verbose_name="Aprobado por supervisor",
    )

    fecha_aprobacion_supervisor = models.DateTimeField(
        null=True, blank=True, verbose_name="Fecha aprobación del supervisor"
    )

    supervisor_rechazo = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="servicios_rechazados_supervisor",
        verbose_name="Rechazado por supervisor",
    )

    supervisor_asigna = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="servicios_asignados_como_supervisor",
    )

    usuario_informe = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="informes_cargados",
        verbose_name="Usuario que cargó el informe",
    )

    motivo_rechazo = models.TextField(blank=True, null=True)

    # === Archivos finales del proyecto ===
    reporte_fotografico = models.FileField(
        upload_to=upload_to_reporte_field,
        storage=_gz_storage,
        blank=True,
        null=True,
        max_length=1024,
    )
    acta_aceptacion_pdf = models.FileField(
        upload_to=upload_to_acta_field,
        storage=_gz_storage,
        blank=True,
        null=True,
        max_length=1024,
        validators=[FileExtensionValidator(["pdf"])],
    )

    # Datos para el acta
    acta_huella_oc = models.CharField(max_length=64, blank=True, default="")
    monto_uf = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Monto en UF para el acta",
    )
    documento_compra = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        help_text="N° de OC/Documento de compra para el acta",
    )

    class Meta:
        managed = True

    def save(self, *args, **kwargs):
        if not self.du:
            ultimo = ServicioCotizado.objects.exclude(du="").order_by("-du").first()
            if ultimo and ultimo.du.isdigit():
                nuevo = str(int(ultimo.du) + 1).zfill(8)
            else:
                nuevo = "00000001"
            # Asegura que no exista el nuevo DU
            while ServicioCotizado.objects.filter(du=nuevo).exists():
                nuevo = str(int(nuevo) + 1).zfill(8)
            self.du = nuevo
        super().save(*args, **kwargs)

    def __str__(self):
        return f"DU {self.du} - {self.id_claro}"


def ruta_entregable_servicio(instance, filename):
    extension = os.path.splitext(filename)[1].lower()
    return f"operaciones/entregables/{instance.servicio_id}/{uuid4().hex}{extension}"


def ruta_ejemplo_entregable(instance, filename):
    extension = os.path.splitext(filename)[1].lower()
    return f"operaciones/entregables/formatos/{uuid4().hex}{extension}"


class FormatoEntregable(models.Model):
    nombre = models.CharField(max_length=500)
    ejemplo = models.FileField(upload_to=ruta_ejemplo_entregable, storage=_gz_storage, max_length=255)
    nombre_original = models.CharField(max_length=255)

    class Meta:
        ordering = ["nombre", "pk"]

    def __str__(self):
        return self.nombre

    @property
    def tipo_visualizacion(self):
        extension = os.path.splitext(self.nombre_original)[1].lower()
        return EntregableServicio.TIPOS_VISUALIZABLES.get(extension)

    @property
    def es_planilla_xlsx(self):
        return self.nombre_original.lower().endswith(".xlsx")


class RequerimientoEntregable(models.Model):
    servicio = models.ForeignKey(
        ServicioCotizado, on_delete=models.CASCADE, related_name="requerimientos_entregables",
    )
    titulo = models.CharField(max_length=500)
    instrucciones = models.TextField(blank=True, max_length=3000)
    extension = models.CharField(max_length=255, blank=True)
    obligatorio = models.BooleanField(default=True)
    formato = models.ForeignKey(FormatoEntregable, on_delete=models.PROTECT, null=True, blank=True)

    class Meta:
        ordering = ["pk"]

    @property
    def extensiones(self):
        return self.extension.split(",") if self.extension else []

    @staticmethod
    def clave_titulo(titulo):
        texto = unicodedata.normalize("NFKD", titulo.casefold())
        return " ".join("".join(c for c in texto if not unicodedata.combining(c)).split())


class PerfilRequerimientoEntregable(models.Model):
    huella = models.CharField(max_length=64, unique=True)
    clave = models.TextField()
    titulo = models.CharField(max_length=500)
    instrucciones = models.TextField(blank=True)
    extension = models.CharField(max_length=255, blank=True)
    obligatorio = models.BooleanField(default=True)
    formato = models.ForeignKey(FormatoEntregable, on_delete=models.SET_NULL, null=True, blank=True)

    @classmethod
    def guardar_desde(cls, requisito):
        clave = requisito.clave_titulo(requisito.titulo)
        cls.objects.update_or_create(
            huella=sha256(clave.encode()).hexdigest(),
            defaults={
                "clave": clave,
                "titulo": requisito.titulo, "instrucciones": requisito.instrucciones,
                "extension": requisito.extension, "obligatorio": requisito.obligatorio,
                "formato_id": requisito.formato_id,
            },
        )


class EntregableServicio(models.Model):
    TITULO_MAX_LENGTH = 500
    EXTENSIONES_ADMITIDAS = (
        "pdf", "doc", "docx", "xls", "xlsx", "csv", "ppt", "pptx", "txt",
        "zip", "jpg", "jpeg", "png",
        "dwg", "dxf", "dwt", "dwf", "dwfx", "dgn",
        "ifc", "rvt", "rfa", "step", "stp", "iges", "igs", "stl", "kml", "kmz",
    )
    EXTENSIONES_DOCUMENTALES = tuple(
        extension for extension in EXTENSIONES_ADMITIDAS
        if extension not in {"jpg", "jpeg", "png"}
    )
    TIPOS_VISUALIZABLES = {
        ".pdf": "application/pdf",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".txt": "text/plain",
        ".csv": "text/plain",
    }

    servicio = models.ForeignKey(
        ServicioCotizado, on_delete=models.CASCADE, related_name="entregables",
    )
    titulo = models.CharField(max_length=TITULO_MAX_LENGTH)
    requerimiento = models.OneToOneField(
        RequerimientoEntregable, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="entrega",
    )
    archivo = models.FileField(
        upload_to=ruta_entregable_servicio, storage=_gz_storage, max_length=255,
    )
    nombre_original = models.CharField(max_length=255)
    adjuntado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
    )
    adjuntado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-adjuntado_en", "-pk"]

    @classmethod
    def extensiones_selector(cls):
        return ",".join(f".{extension}" for extension in cls.EXTENSIONES_ADMITIDAS)

    @property
    def tipo_visualizacion(self):
        extension = os.path.splitext(self.nombre_original)[1].lower()
        return self.TIPOS_VISUALIZABLES.get(extension)

    @property
    def es_planilla_xlsx(self):
        return self.nombre_original.lower().endswith(".xlsx")


class SesionFotos(models.Model):
    """
    Sesión de reporte fotográfico por servicio (proyecto).
    Guarda estado del flujo y si es proyecto especial (sin lista fija).
    """
    ESTADOS = [
        ('asignado', 'Asignado'),
        ('en_proceso', 'En proceso'),
        ('en_revision_supervisor', 'En revisión del supervisor'),
        ('rechazado_supervisor', 'Rechazado por supervisor'),
        ('aprobado_supervisor', 'Aprobado por supervisor'),
        ('rechazado_pm', 'Rechazado por PM'),
        ('aprobado_pm', 'Aprobado por PM'),
    ]

    servicio = models.OneToOneField(
        ServicioCotizado, on_delete=models.CASCADE, related_name='sesion_fotos'
    )
    estado = models.CharField(
        max_length=32, choices=ESTADOS, default='asignado')
    proyecto_especial = models.BooleanField(default=False)
    requisitos_preasignacion = models.JSONField(default=list, blank=True)

    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Sesión fotos DU{self.servicio.du} ({self.servicio.id_claro})"


class SesionFotoTecnico(models.Model):
    ESTADOS = [
        ('asignado', 'Asignado'),
        ('en_proceso', 'En proceso'),
        ('en_revision_supervisor', 'En revisión del supervisor'),
        ('rechazado_supervisor', 'Rechazado por supervisor'),
        ('aprobado_supervisor', 'Aprobado por supervisor'),
        ('rechazado_pm', 'Rechazado por PM'),
        ('aprobado_pm', 'Aprobado por PM'),
    ]

    sesion = models.ForeignKey(
        SesionFotos, on_delete=models.CASCADE, related_name='asignaciones'
    )
    tecnico = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='asignaciones_fotos'
    )
    estado = models.CharField(
        max_length=32, choices=ESTADOS, default='asignado')
    aceptado_en = models.DateTimeField(blank=True, null=True)
    finalizado_en = models.DateTimeField(blank=True, null=True)
    reintento_habilitado = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.sesion} -> {self.tecnico}"


import re
import unicodedata  # si aún no los tienes en models.py

# imports (arriba del models.py)
from django.db.models import Q


def _norm_title_m(s: str) -> str:
    s = (s or "").strip().lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", s)


class RequisitoFoto(models.Model):
    tecnico_sesion = models.ForeignKey(
        SesionFotoTecnico, on_delete=models.CASCADE, related_name='requisitos'
    )
    titulo = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True, default="")
    obligatorio = models.BooleanField(default=True)
    ETAPA_CHOICES = (
        ("", "Sin etapa"),
        ("antes", "Antes"),
        ("durante", "Durante"),
        ("despues", "Después"),
    )
    etapa = models.CharField(
        max_length=10,
        choices=ETAPA_CHOICES,
        default="",
        blank=True,
    )
    orden = models.PositiveIntegerField(default=0)
    activo = models.BooleanField(default=True)

    # NUEVO: título normalizado (para comparar/constraint)
    titulo_norm = models.CharField(max_length=220, db_index=True, editable=False, default="")

    class Meta:
        ordering = ['orden', 'id']
        constraints = [
            # ÚNICO por asignación y título normalizado SOLO cuando activo=True
            models.UniqueConstraint(
                fields=['tecnico_sesion', 'titulo_norm'],
                name='uq_req_norm_asig_activo',
                condition=Q(activo=True),
            ),
        ]

    def save(self, *args, **kwargs):
        self.titulo_norm = _norm_title_m(self.titulo)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"[{self.orden}] {self.titulo}"

class EvidenciaFoto(models.Model):
    tecnico_sesion = models.ForeignKey(
        SesionFotoTecnico, on_delete=models.CASCADE, related_name='evidencias'
    )
    cargada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="evidencias_cargadas_desde_revision",
    )
    requisito = models.ForeignKey(
        RequisitoFoto, on_delete=models.SET_NULL, null=True, blank=True, related_name='evidencias'
    )
    imagen = models.FileField(
        upload_to=upload_to_evidencia,
        storage=_gz_storage, max_length=1024
    )
    nota = models.TextField(blank=True, default="")

    ubicacion_referencia = models.JSONField(null=True, blank=True)

    # Metadatos de captura
    lat = models.FloatField(blank=True, null=True)
    lng = models.FloatField(blank=True, null=True)
    gps_accuracy_m = models.FloatField(blank=True, null=True)
    client_taken_at = models.DateTimeField(blank=True, null=True)
    tomada_en = models.DateTimeField(auto_now_add=True)

    # Para proyectos especiales (cuando no hay requisito asociado)
    titulo_manual = models.CharField(max_length=200, blank=True, default="")
    direccion_manual = models.CharField(max_length=200, blank=True, default="")

    def __str__(self):
        return f"Evidencia {self.id} de {self.tecnico_sesion}"


# operaciones/models.py (añade al final del archivo, junto a tus imports existentes)


def _name_slug(user) -> str:
    base = (getattr(user, "get_full_name", lambda: "")()
            or getattr(user, "username", "")
            or "").strip()
    return slugify(base) or "user"


def upload_to_payment_receipt(instance, filename: str) -> str:
    """
    operaciones/pagos/<YYYY-MM>/<nombre-slug>/receipt_<uuid>.<ext>
    """
    _, ext = os.path.splitext(filename or "")
    ext = (ext or ".pdf").lower()
    folder = _name_slug(getattr(instance, "technician", None))
    return f"operaciones/pagos/{instance.month}/{folder}/receipt_{uuid4().hex}{ext}"


class MonthlyPayment(models.Model):
    """
    1 registro por técnico y MES de pago (YYYY-MM).
    amount = total mensual prorrateado desde producción aprobada.
    """
    STATUS = [
        ("pending_user", "Pendiente aprobación del técnico"),
        ("approved_user", "Aprobado por el técnico"),
        ("rejected_user", "Rechazado por el técnico"),
        ("pending_payment", "Pendiente de pago"),
        ("paid", "Pagado"),
    ]

    technician = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="monthly_payments",
    )
    concepto = models.CharField(
        max_length=16, choices=[("tecnica", "Técnica"), ("coordinacion", "Coordinación")],
        default="tecnica",
    )
    month = models.CharField(max_length=7, db_index=True)  # YYYY-MM
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    status = models.CharField(max_length=20, choices=STATUS,
                              default="pending_user", db_index=True)
    reject_reason = models.TextField(blank=True, default="")

    # Líneas del pago técnico fijadas al aprobarlo. Los pagos anteriores no tienen desglose histórico.
    detalle_tecnico_aprobado = models.JSONField(null=True, blank=True, editable=False)

    # Mes efectivo en que se marcó como pagado (YYYY-MM)
    paid_month = models.CharField(max_length=7, blank=True, default="")

    # Comprobante en Wasabi
    receipt = models.FileField(
        upload_to=upload_to_payment_receipt,
        storage=_gz_storage,
        validators=[FileExtensionValidator(["pdf", "jpg", "jpeg", "png"])],
        blank=True, null=True, max_length=1024,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["technician", "month"], condition=models.Q(concepto="tecnica"),
                name="pago_tecnico_mes_unico",
            ),
        ]
        ordering = ["-month", "technician_id"]
        indexes = [
            models.Index(fields=["month", "status"]),
            models.Index(fields=["technician", "month"]),
        ]

    def __str__(self):
        return f"{self.technician} • {self.month} • {self.amount}"

    def mark_paid(self, paid_month: str | None = None):
        if not paid_month:
            paid_month = _yyyy_mm(timezone.now())
        self.status = "paid"
        self.paid_month = paid_month
        self.save(update_fields=["status", "paid_month", "updated_at"])


class TarifaTecnico(models.Model):
    """
    Tarifa individual por servicio y técnico.

    Cada registro representa un cambio de tarifa.
    Se conserva el historial de modificaciones.
    """

    tecnico = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="historial_tarifas_operaciones",
    )

    mes_vigencia = models.CharField(
        max_length=7,
        db_index=True,
        help_text="Mes de vigencia en formato YYYY-MM.",
    )

    monto = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )

    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tarifas_operaciones_registradas",
    )

    fecha_registro = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["-mes_vigencia", "-fecha_registro", "-id"]
        indexes = [
            models.Index(fields=["tecnico", "mes_vigencia"]),
        ]
        verbose_name = "Tarifa de técnico"
        verbose_name_plural = "Tarifas de técnicos"

    def __str__(self):
        return f"{self.tecnico} | " f"{self.mes_vigencia} | " f"${self.monto}"


class ActividadProyecto(models.Model):
    """
    Actividades asociadas a los proyectos existentes
    del módulo de facturación.

    Cada actividad puede tener un precio de referencia
    utilizado para completar inicialmente las tarifas
    de los técnicos seleccionados.

    El precio de referencia NO determina automáticamente
    el pago de un técnico.

    Los importes individuales se almacenan en
    TarifaActividadTecnico y pueden ser diferentes
    para cada trabajador.
    """

    proyecto = models.ForeignKey(
        "facturacion.Proyecto",
        on_delete=models.PROTECT,
        related_name="actividades_operacionales",
    )

    nombre = models.CharField(
        max_length=255,
    )

    # ============================================================
    # PRECIO DE REFERENCIA
    # ============================================================

    precio_referencia = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=(
            "Precio base sugerido para los técnicos de esta "
            "actividad. Puede modificarse individualmente "
            "para cada trabajador."
        ),
    )

    # ============================================================
    # ESTADO
    # ============================================================

    activa = models.BooleanField(
        default=True,
    )

    # ============================================================
    # AUDITORÍA
    # ============================================================

    fecha_creacion = models.DateTimeField(
        auto_now_add=True,
    )

    # ============================================================
    # CONFIGURACIÓN
    # ============================================================

    class Meta:
        ordering = [
            "proyecto_id",
            "nombre",
        ]

        constraints = [
            models.UniqueConstraint(
                fields=[
                    "proyecto",
                    "nombre",
                ],
                name="unique_actividad_por_proyecto",
            ),
        ]

        verbose_name = "Actividad de proyecto"
        verbose_name_plural = "Actividades de proyectos"

    # ============================================================
    # REPRESENTACIÓN
    # ============================================================

    @property
    def es_correctivo(self):
        return self.nombre.strip().casefold() == "correctivo"

    def __str__(self):
        return f"{self.proyecto.nombre} | {self.nombre}"


class TarifaActividadTecnico(models.Model):
    """
    Tarifas individuales por actividad y técnico.

    Permite registrar diferentes tarifas por mes
    sin modificar las tarifas históricas existentes.

    Las tarifas pueden activarse o desactivarse
    sin eliminar sus registros históricos.
    """

    actividad = models.ForeignKey(
        "operaciones.ActividadProyecto",
        on_delete=models.PROTECT,
        related_name="tarifas_tecnicos",
    )

    tecnico = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="tarifas_por_actividad",
    )

    mes_vigencia = models.CharField(
        max_length=7,
        db_index=True,
        help_text="Mes de vigencia en formato YYYY-MM.",
    )

    monto = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )

    # ============================================================
    # ESTADO DE LA TARIFA
    # ============================================================

    utilizada = models.BooleanField(default=False, editable=False)

    activa = models.BooleanField(
        default=True,
        db_index=True,
        help_text=("Indica si la tarifa puede utilizarse " "en nuevas operaciones."),
    )

    # ============================================================
    # AUDITORÍA DE DESACTIVACIÓN
    # ============================================================

    fecha_desactivacion = models.DateTimeField(
        null=True,
        blank=True,
    )

    desactivada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tarifas_actividad_desactivadas",
    )

    # ============================================================
    # AUDITORÍA DE REGISTRO
    # ============================================================

    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tarifas_actividad_registradas",
    )

    fecha_registro = models.DateTimeField(
        auto_now_add=True,
    )

    # ============================================================
    # CONFIGURACIÓN
    # ============================================================

    class Meta:
        ordering = [
            "-mes_vigencia",
            "-fecha_registro",
            "-id",
        ]

        indexes = [
            models.Index(
                fields=[
                    "actividad",
                    "tecnico",
                    "mes_vigencia",
                ],
            ),
        ]

        verbose_name = "Tarifa por actividad"
        verbose_name_plural = "Tarifas por actividad"

    # ============================================================
    # REPRESENTACIÓN
    # ============================================================

    def __str__(self):
        estado = "Activa" if self.activa else "Desactivada"

        return (
            f"{self.actividad} | "
            f"{self.tecnico} | "
            f"{self.mes_vigencia} | "
            f"${self.monto} | "
            f"{estado}"
        )


class MontoTecnicoServicio(models.Model):
    """
    Importe individual aplicado a un técnico por DU.

    Permitirá conservar el monto aprobado aunque
    posteriormente cambien las tarifas.
    """

    servicio = models.ForeignKey(
        "operaciones.ServicioCotizado",
        on_delete=models.PROTECT,
        related_name="montos_tecnicos",
    )

    tecnico = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="montos_por_servicio",
    )

    monto = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )

    aprobado = models.BooleanField(
        default=False,
    )

    fecha_aprobacion = models.DateTimeField(
        null=True,
        blank=True,
    )

    fecha_creacion = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["servicio", "tecnico"],
                name="unique_monto_tecnico_servicio",
            ),
        ]

        verbose_name = "Monto individual por servicio"
        verbose_name_plural = "Montos individuales por servicio"

    def __str__(self):
        return f"DU{self.servicio.du} | " f"{self.tecnico} | " f"${self.monto}"


class TarifaCoordinacion(models.Model):
    actividad = models.ForeignKey(ActividadProyecto, on_delete=models.PROTECT)
    vigente_desde = models.DateField()
    valor = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["actividad_id", "-vigente_desde"]
        constraints = [
            models.UniqueConstraint(fields=["actividad", "vigente_desde"], name="coord_tarifa_fecha_unica"),
            models.CheckConstraint(condition=models.Q(valor__gt=0), name="coord_tarifa_positiva"),
        ]


class ProduccionCoordinacion(models.Model):
    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente de revisión"
        APROBADA = "aprobada", "Aprobada"
        RECHAZADA = "rechazada", "Rechazada"
        ACEPTADA = "aceptada", "Aceptada para pago"

    servicio = models.OneToOneField(ServicioCotizado, on_delete=models.PROTECT, related_name="coordinacion")
    coordinador = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="produccion_coordinacion")
    tarifa = models.ForeignKey(TarifaCoordinacion, on_delete=models.PROTECT, null=True, blank=True)
    valor = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    mes = models.CharField(max_length=7, db_index=True)
    asignada_en = models.DateTimeField(default=timezone.now)
    estado = models.CharField(max_length=12, choices=Estado.choices, default=Estado.PENDIENTE)
    descuento = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    motivo = models.TextField(blank=True)
    revisada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    revisada_en = models.DateTimeField(null=True, blank=True)
    aceptada_en = models.DateTimeField(null=True, blank=True)
    pago = models.ForeignKey(MonthlyPayment, on_delete=models.PROTECT, null=True, blank=True, related_name="lineas_coordinacion")

    @property
    def neto(self):
        return self.valor - self.descuento if self.valor is not None else None
