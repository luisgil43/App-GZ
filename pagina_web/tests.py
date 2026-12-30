from datetime import timedelta
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from usuarios.models import Rol

from .models import Adjunto, Auditoria, Configuracion, Contenido, Imagen, Notificacion, Solicitud, Visita


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", SECURE_SSL_REDIRECT=False)
class PaginaWebTests(TestCase):
    def setUp(self):
        cache.clear()
        self.datos = {
            "nombre": "Contacto de prueba", "empresa": "Empresa de prueba", "correo": "web@example.test",
            "telefono": "123", "motivo": "Información comercial", "asunto": "Consulta", "mensaje": "Consulta de prueba",
            "consentimiento": "on", "clave_envio": uuid4(),
        }

    def url(self, nombre, *args):
        return reverse(f"pagina_web:{nombre}", args=args)

    def usuario(self, rol):
        user = get_user_model().objects.create_user(username=rol)
        user.roles.add(Rol.objects.get_or_create(nombre=rol)[0])
        return user

    def test_rutas_publicas_con_carga_inicial(self):
        for nombre in ("inicio", "nosotros", "servicios", "aplicaciones",
                       "ofertas", "postular", "contacto", "cotizaciones", "privacidad", "sitemap", "robots"):
            with self.subTest(nombre=nombre):
                self.assertEqual(self.client.get(self.url(nombre)).status_code, 200)
        servicio = Contenido.publicados("servicios").first()
        self.assertContains(self.client.get(self.url("detalle_servicios", servicio.slug)), servicio.titulo)
        self.assertEqual(self.client.get("/").url, "/dashboard/")
        self.assertEqual(self.client.get("/web/clientes/").status_code, 404)
        self.assertEqual(self.client.get("/web/proyectos/").status_code, 404)
        self.assertNotContains(self.client.get(self.url("sitemap")), "/web/proyectos/")
        self.assertContains(self.client.get(self.url("aplicaciones")), "De la foto al reporte")
        catalogo = self.client.get(self.url("servicios"))
        self.assertContains(catalogo, 'class="ficha-servicio"', count=6)
        self.assertNotContains(catalogo, ">Cambio de pernos<")
        self.assertEqual(Contenido.publicados("clientes").count(), 3)
        self.assertEqual(Contenido.publicados("proyectos").count(), 0)

    def test_contacto_registra_y_envia_confirmaciones(self):
        url = self.url("contacto")
        with self.captureOnCommitCallbacks(execute=True):
            respuesta = self.client.post(url, {**self.datos, "ubicacion": "Santiago"})
        self.assertRedirects(respuesta, self.url("confirmacion"))
        solicitud = Solicitud.objects.get()
        self.assertEqual(solicitud.estado, "Nueva")
        self.assertEqual(solicitud.ubicacion, "Santiago")
        self.assertEqual(Notificacion.objects.filter(estado="Enviado").count(), 2)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].reply_to, [solicitud.correo])
        self.client.post(url, self.datos)
        self.assertEqual(Solicitud.objects.count(), 1)

    def test_fallo_de_correo_conserva_solicitud_y_se_puede_reintentar(self):
        with patch("pagina_web.correos.EmailMultiAlternatives.send", side_effect=OSError("detalle privado")):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(self.url("contacto"), self.datos)
        aviso = Notificacion.objects.first()
        self.assertEqual(aviso.estado, "Fallido")
        self.assertEqual(aviso.historial.get().error, "OSError")
        self.client.force_login(self.usuario("facturacion"))
        self.assertEqual(self.client.post(self.url("reintentar", aviso.pk)).status_code, 302)
        aviso.refresh_from_db()
        self.assertEqual(aviso.estado, "Enviado")
        self.assertEqual(aviso.historial.count(), 2)

    def test_permisos_panel_y_descargas(self):
        url = self.url("dashboard")
        self.assertEqual(self.client.get(url).status_code, 302)
        for rol, estado in (("usuario", 403), ("pm", 403), ("admin", 200), ("facturacion", 200)):
            self.client.force_login(self.usuario(rol))
            self.assertEqual(self.client.get(url).status_code, estado)
            self.assertEqual(self.client.get(self.url("gestion_lista", "postulacion")).status_code, estado)
        with TemporaryDirectory() as directorio, patch.object(
            Adjunto._meta.get_field("archivo"), "storage", FileSystemStorage(location=directorio)
        ):
            solicitud = Solicitud.objects.create(tipo="postulacion", clave_envio=uuid4())
            adjunto = Adjunto.objects.create(solicitud=solicitud, nombre="cv.pdf",
                                             archivo=SimpleUploadedFile("cv.pdf", b"archivo"))
            descarga = self.url("descargar", adjunto.pk)
            respuesta = self.client.get(descarga)
            self.assertEqual(respuesta.status_code, 200)
            self.assertEqual(b"".join(respuesta.streaming_content), b"archivo")
            respuesta.close()
            self.assertTrue(Auditoria.objects.filter(accion="Descargar documento").exists())
            self.client.force_login(get_user_model().objects.get(username="pm"))
            self.assertEqual(self.client.get(descarga).status_code, 403)

    def test_oferta_cerrada_y_archivo_invalido(self):
        oferta = Contenido.objects.create(tipo="ofertas", titulo="Prueba", slug="prueba", estado="publicado",
                                         fecha_cierre=timezone.localdate() - timedelta(days=1))
        self.assertEqual(self.client.get(self.url("detalle_ofertas", oferta.slug)).status_code, 404)
        self.assertEqual(self.client.post(self.url("postular_oferta", oferta.slug), self.datos).status_code, 404)
        datos = {**self.datos, "region": "RM", "comuna": "Santiago", "especialidad": "Fibra",
                 "experiencia": 1, "disponibilidad": "Inmediata", "cargo": "Técnico",
                 "adjunto": SimpleUploadedFile("falso.pdf", b"MZ", content_type="application/pdf")}
        self.assertContains(self.client.post(self.url("postular"), datos), "Formato o contenido inválido")
        self.assertFalse(Solicitud.objects.exists())

    def test_csrf_y_analitica_agregada(self):
        self.assertEqual(Client(enforce_csrf_checks=True).post(self.url("contacto"), self.datos).status_code, 403)
        self.client.get(self.url("inicio"), HTTP_USER_AGENT="Mozilla mobile")
        self.client.get(self.url("inicio"), HTTP_USER_AGENT="Mozilla mobile")
        self.client.get(self.url("inicio"), HTTP_USER_AGENT="SearchBot")
        self.assertEqual(Visita.objects.get().cantidad, 2)

    def test_publicacion_y_vista_previa(self):
        servicio = Contenido.objects.create(tipo="servicios", titulo="Borrador de prueba", slug="borrador")
        url = self.url("detalle_servicios", servicio.slug)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.usuario("admin"))
        self.assertContains(self.client.get(self.url("previa", servicio.pk)), servicio.titulo)
        respuesta = self.client.post(self.url("editar", "servicios", servicio.pk), {
            "titulo": servicio.titulo, "slug": servicio.slug, "orden": 0, "activo": "on", "estado": "publicado",
        })
        self.assertEqual(respuesta.status_code, 302)
        self.assertContains(self.client.get(url), servicio.titulo)
        self.assertTrue(Auditoria.objects.filter(registro=servicio.pk, accion="Cambiar estado").exists())

    def test_cotizacion_y_postulacion_con_documentos_validos(self):
        import pymupdf

        with pymupdf.open() as documento:
            documento.new_page()
            pdf = documento.tobytes()
        servicio = Contenido.publicados("servicios").first()
        with TemporaryDirectory() as directorio, patch.object(
            Adjunto._meta.get_field("archivo"), "storage", FileSystemStorage(location=directorio)
        ):
            respuesta = self.client.post(self.url("cotizaciones"), {
                **self.datos, "region": "RM", "comuna": "Santiago", "ubicacion": "Ubicación de prueba",
                "servicios": [servicio.pk], "adjunto": [
                    SimpleUploadedFile("plano.pdf", pdf), SimpleUploadedFile("especificaciones.pdf", pdf),
                ],
            })
            self.assertRedirects(respuesta, self.url("confirmacion"))
            cotizacion = Solicitud.objects.get(tipo="cotizaciones")
            self.assertEqual(cotizacion.servicios.get(), servicio)
            self.assertEqual(cotizacion.adjuntos.count(), 2)
            oferta = Contenido.objects.create(tipo="ofertas", titulo="Prueba", slug="activa", estado="publicado")
            respuesta = self.client.post(self.url("postular_oferta", oferta.slug), {
                **self.datos, "clave_envio": uuid4(), "region": "RM", "comuna": "Santiago",
                "especialidad": "Fibra", "experiencia": 0, "disponibilidad": "Inmediata",
                "cargo": "Técnico", "adjunto": SimpleUploadedFile("cv.pdf", pdf),
            })
            self.assertRedirects(respuesta, self.url("confirmacion"))
            postulacion = Solicitud.objects.get(tipo="postulacion")
            self.assertEqual(postulacion.oferta, oferta)
            self.assertTrue(postulacion.adjuntos.get().archivo.name.startswith("pagina_web/privado/"))

    def test_filtro_y_exportacion_solo_por_perfil_autorizado(self):
        self.client.post(self.url("contacto"), self.datos)
        url = self.url("exportar", "contacto")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.usuario("admin"))
        self.assertContains(self.client.get(url), "Contacto de prueba")
        self.assertNotContains(self.client.get(url, {"estado": "Cerrada"}), "Contacto de prueba")

    def test_proyecto_publico_requiere_evidencia_autorizada(self):
        imagen = Imagen.objects.create(titulo="Foto de prueba", alt="Foto de prueba", archivo="prueba.webp")
        proyecto = Contenido.objects.create(
            tipo="proyectos", estado="publicado", titulo="Proyecto de prueba", slug="prueba",
            region="Región de prueba", necesidad="Necesidad registrada", descripcion="Alcance ejecutado",
            resultado="Resultado documentado", fecha_inicio=timezone.localdate(), imagen=imagen,
        )
        detalle = self.url("detalle_proyectos", proyecto.slug)
        self.assertEqual(self.client.get(detalle).status_code, 404)
        self.assertEqual(self.client.get(self.url("imagen", imagen.pk)).status_code, 404)
        proyecto.fotografias_autorizadas = True
        proyecto.save(update_fields=["fotografias_autorizadas"])
        self.assertContains(self.client.get(detalle), "Resultado documentado")
        self.assertContains(self.client.get(self.url("inicio")), self.url("proyectos"))
        self.assertContains(self.client.get(self.url("sitemap")), detalle)

    def test_menu_gestion_abre_listados_con_registros(self):
        from .administracion import MODULOS, GRUPOS
        from .models import Imagen

        self.client.force_login(self.usuario("facturacion"))
        Imagen.objects.create(titulo="Imagen de prueba", alt="Prueba", archivo="prueba.webp")
        for tipo in ("cotizaciones", "contacto", "postulacion"):
            Solicitud.objects.create(tipo=tipo, nombre=f"Prueba {tipo}", clave_envio=uuid4())
        for modulo in MODULOS + [clave for _, claves in GRUPOS for clave in claves]:
            with self.subTest(modulo=modulo):
                url = self.url("analitica") if modulo == "analitica" else self.url("gestion_lista", modulo)
                self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get(self.url("configuracion")).status_code, 200)

    def test_dashboard_graficos_respetan_periodo_y_separan_solicitudes(self):
        self.client.force_login(self.usuario("facturacion"))
        hoy = timezone.localdate()
        Visita.objects.create(dia=hoy, pagina="/web/", dispositivo="Escritorio", cantidad=5)
        Visita.objects.create(dia=hoy - timedelta(days=8), pagina="/web/", dispositivo="Escritorio", cantidad=20)
        Solicitud.objects.create(tipo="cotizaciones", nombre="Cotización de prueba", clave_envio=uuid4())
        Solicitud.objects.create(tipo="postulacion", nombre="Postulación de prueba", clave_envio=uuid4())
        respuesta = self.client.get(self.url("dashboard"), {"dias": "7"})
        visitas = respuesta.context["graficos"][0]
        self.assertEqual(visitas["total"], 5)
        self.assertEqual([barra["valor"] for barra in visitas["barras"]], [0, 0, 0, 0, 0, 0, 5])
        self.assertContains(respuesta, "<summary>Cotizaciones</summary>", html=True)
        self.assertContains(respuesta, "<summary>Contratación</summary>", html=True)
        self.assertContains(respuesta, "Cotización de prueba")
        self.assertContains(respuesta, "Postulación de prueba")
