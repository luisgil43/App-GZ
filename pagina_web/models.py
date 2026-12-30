from uuid import uuid4

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.utils import timezone

from operaciones.storage_backends import GZWasabiStorage


def storage():
    if settings.DEBUG:
        return FileSystemStorage(location=settings.BASE_DIR / "pagina_web_privado")
    return GZWasabiStorage(
        bucket_name=settings.AWS_STORAGE_BUCKET_NAME,
        object_parameters={"CacheControl": "private, no-store"},
    )


def ruta_archivo(instance, name):
    extension = name.rsplit(".", 1)[-1].lower()
    area = "publico/imagenes" if isinstance(instance, Imagen) else "privado/solicitudes"
    return f"pagina_web/{area}/{uuid4().hex}.{extension}"


class Imagen(models.Model):
    titulo = models.CharField(max_length=150)
    categoria = models.CharField(max_length=80, blank=True)
    alt = models.CharField(max_length=200)
    archivo = models.ImageField(storage=storage, upload_to=ruta_archivo)
    creado = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.titulo


class Contenido(models.Model):
    TIPOS = [(k, v) for k, v in (
        ("portada", "Portada"), ("corporativa", "Información corporativa"),
        ("servicios", "Servicios"), ("proyectos", "Proyectos"),
        ("clientes", "Clientes"), ("ofertas", "Ofertas laborales"),
        ("privacidad", "Privacidad"), ("aplicaciones", "App de gestión"),
    )]
    tipo = models.CharField(max_length=20, choices=TIPOS)
    titulo = models.CharField(max_length=180)
    slug = models.SlugField(max_length=160)
    categoria = models.CharField(max_length=120, blank=True)
    resumen = models.CharField(max_length=300, blank=True)
    descripcion = models.TextField(blank=True)
    imagen = models.ForeignKey(Imagen, null=True, blank=True, on_delete=models.PROTECT, related_name="portadas")
    imagen_inicial = models.CharField(max_length=120, blank=True)
    galeria = models.ManyToManyField(Imagen, blank=True, related_name="galerias")
    cliente = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="proyectos_web", limit_choices_to={"tipo": "clientes"})
    servicios = models.ManyToManyField("self", symmetrical=False, blank=True, limit_choices_to={"tipo": "servicios"})
    region = models.CharField(max_length=100, blank=True)
    comuna = models.CharField(max_length=100, blank=True)
    link = models.URLField(blank=True)
    fecha_inicio = models.DateField(null=True, blank=True)
    fecha_cierre = models.DateField(null=True, blank=True)
    funciones = models.TextField(blank=True)
    requisitos = models.TextField(blank=True)
    experiencia = models.CharField(max_length=120, blank=True)
    jornada = models.CharField(max_length=100, blank=True)
    contrato = models.CharField(max_length=100, blank=True)
    vacantes = models.PositiveIntegerField(null=True, blank=True)
    estado = models.CharField(max_length=12, choices=[(x, x.capitalize()) for x in ("borrador", "publicado", "cerrado", "archivado")], default="borrador")
    activo = models.BooleanField(default=True)
    destacado = models.BooleanField(default=False)
    linea_comercial = models.BooleanField("Mostrar en el catálogo de servicios", default=False)
    necesidad = models.TextField("Necesidad del cliente", blank=True)
    resultado = models.TextField("Resultado verificable", blank=True)
    fotografias_autorizadas = models.BooleanField("Fotografías propias autorizadas", default=False)
    orden = models.PositiveIntegerField(default=0)
    seo_titulo = models.CharField(max_length=100, blank=True)
    seo_descripcion = models.CharField(max_length=180, blank=True)
    actualizado = models.DateTimeField(auto_now=True)
    editor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ("orden", "pk")
        constraints = [models.UniqueConstraint(fields=["tipo", "slug"], name="web_tipo_slug")]
        indexes = [models.Index(fields=["tipo", "estado", "activo", "orden"])]

    def __str__(self):
        return self.titulo

    @classmethod
    def publicados(cls, tipo):
        qs = cls.objects.filter(tipo=tipo, estado="publicado", activo=True).select_related("imagen")
        if tipo == "proyectos":
            qs = qs.filter(
                fotografias_autorizadas=True, imagen__isnull=False,
                fecha_inicio__lte=timezone.localdate(),
            ).exclude(region="").exclude(necesidad="").exclude(descripcion="").exclude(resultado="")
        if tipo == "ofertas":
            hoy = timezone.localdate()
            qs = qs.filter(models.Q(fecha_inicio__lte=hoy) | models.Q(fecha_inicio=None))
            qs = qs.filter(models.Q(fecha_cierre__gte=hoy) | models.Q(fecha_cierre=None))
        return qs


class Configuracion(models.Model):
    titulo_inicio = models.CharField(max_length=180, default="Construimos y mantenemos la infraestructura que conecta a Chile.")
    texto_inicio = models.CharField(max_length=300, default="Soluciones especializadas en infraestructura de telecomunicaciones, mantenimiento estructural de torres y redes de fibra óptica.")
    marca = models.CharField(max_length=120, default="MILTEL – Grupo GZS")
    razon_social = models.CharField(max_length=140, default="GZ SERVICES AND BUSINESS SPA")
    rut = models.CharField(max_length=20, default="77.084.679-K")
    giro = models.CharField(max_length=150, default="Servicio de ingeniería de telecomunicaciones y construcciones.")
    direccion = models.CharField(max_length=200, default="Cerro El Plomo 5931, oficina 1011, piso 10, Las Condes, Santiago, Chile.")
    comuna = models.CharField(max_length=100, default="Las Condes")
    destinatarios = models.TextField(default="lsuarez@grupogzs.com")
    pie = models.CharField(max_length=240, default="Infraestructura de telecomunicaciones y fibra óptica.")
    seo_descripcion = models.CharField(max_length=180, blank=True)
    logo = models.ForeignKey(Imagen, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    favicon = models.ForeignKey(Imagen, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    enlace_corporativo = models.URLField(blank=True)
    app_google_play = models.URLField("Enlace de Google Play", blank=True)
    app_app_store = models.URLField("Enlace de App Store", blank=True)
    max_mb = models.PositiveSmallIntegerField(default=10)
    confirmar_por_correo = models.BooleanField(default=True)
    mostrar_proyectos = models.BooleanField(default=True)
    mostrar_clientes = models.BooleanField(default=True)

    @classmethod
    def actual(cls):
        return cls.objects.filter(pk=1).first() or cls(pk=1)


class Solicitud(models.Model):
    TIPOS = [("contacto", "Contacto comercial"), ("cotizaciones", "Solicitud de cotización"), ("postulacion", "Postulación laboral")]
    ESTADOS = {
        "contacto": ["Nueva", "En revisión", "Cerrada", "Archivada"],
        "cotizaciones": ["Nueva", "En revisión", "Pendiente de información", "Cotizada", "Aceptada", "Rechazada", "Cerrada"],
        "postulacion": ["Nueva", "En revisión", "Preseleccionada", "Entrevista", "Seleccionada", "No seleccionada", "Archivada"],
    }
    referencia = models.UUIDField(default=uuid4, unique=True, editable=False)
    tipo = models.CharField(max_length=16, choices=TIPOS)
    nombre = models.CharField(max_length=150)
    empresa = models.CharField(max_length=150, blank=True)
    rut = models.CharField(max_length=20, blank=True)
    cargo = models.CharField(max_length=120, blank=True)
    correo = models.EmailField()
    telefono = models.CharField(max_length=40)
    asunto = models.CharField(max_length=150, blank=True)
    motivo = models.CharField(max_length=100, blank=True)
    mensaje = models.TextField(blank=True)
    servicios = models.ManyToManyField(Contenido, blank=True)
    oferta = models.ForeignKey(Contenido, null=True, blank=True, on_delete=models.SET_NULL, related_name="postulaciones")
    region = models.CharField(max_length=100, blank=True)
    comuna = models.CharField(max_length=100, blank=True)
    ubicacion = models.CharField(max_length=180, blank=True)
    fecha_inicio = models.DateField(null=True, blank=True)
    especialidad = models.CharField(max_length=120, blank=True)
    experiencia = models.PositiveSmallIntegerField(null=True, blank=True)
    disponibilidad = models.CharField(max_length=120, blank=True)
    consentimiento = models.BooleanField(default=False)
    estado = models.CharField(max_length=35, default="Nueva")
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    observaciones = models.TextField(blank=True)
    clave_envio = models.UUIDField(unique=True)
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-creado",)
        indexes = [models.Index(fields=["tipo", "estado", "-creado"])]

    def __str__(self):
        return self.nombre


class Adjunto(models.Model):
    solicitud = models.ForeignKey(Solicitud, related_name="adjuntos", on_delete=models.CASCADE)
    nombre = models.CharField(max_length=150)
    archivo = models.FileField(storage=storage, upload_to=ruta_archivo)


class Auditoria(models.Model):
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    modulo = models.CharField(max_length=40)
    registro = models.PositiveIntegerField()
    accion = models.CharField(max_length=50)
    cambios = models.CharField(max_length=250, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-fecha",)
        indexes = [models.Index(fields=["modulo", "registro", "-fecha"])]


class Notificacion(models.Model):
    solicitud = models.ForeignKey(Solicitud, related_name="notificaciones", on_delete=models.CASCADE)
    confirmacion = models.BooleanField(default=False)
    destino = models.EmailField()
    estado = models.CharField(max_length=12, default="Pendiente", db_index=True)
    intentos = models.PositiveIntegerField(default=0)
    actualizado = models.DateTimeField(auto_now=True)


class IntentoCorreo(models.Model):
    notificacion = models.ForeignKey(Notificacion, related_name="historial", on_delete=models.CASCADE)
    estado = models.CharField(max_length=12)
    error = models.CharField(max_length=100, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)


class Visita(models.Model):
    dia = models.DateField()
    pagina = models.CharField(max_length=200)
    dispositivo = models.CharField(max_length=12)
    cantidad = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["dia", "pagina", "dispositivo"], name="web_visita_diaria")]
