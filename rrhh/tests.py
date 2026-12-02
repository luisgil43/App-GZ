import re
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

import fitz
from cryptography.fernet import Fernet
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.files.storage import FileSystemStorage
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from liquidaciones.models import Liquidacion
from liquidaciones.views import _estampar_firma_trabajador
from usuarios.models import FirmaRepresentanteLegal, Rol

from .entrega_documental import procesar_liquidaciones_pendientes
from .models import (
    AutorizacionDocumentacionLaboral, ContratoTrabajo, CronogramaPago,
    EntregaDocumentacionLaboral, RegistroHuellaLaboral,
)


class PresentacionFirmaLiquidacionTests(SimpleTestCase):
    def test_firma_y_huella_ficticia_quedan_visibles_lado_a_lado(self):
        marcas = []
        for color in ("black", "navy"):
            imagen = BytesIO()
            Image.new("RGB", (32, 20), color).save(imagen, format="PNG")
            marcas.append(imagen.getvalue())

        with fitz.open() as documento:
            pagina = documento.new_page()
            _estampar_firma_trabajador(
                pagina, fitz.Rect(345, 680, 550, 720), marcas[0], huella_registrada=marcas[1],
            )
            firma, huella = pagina.get_image_info()
            self.assertLess(firma["bbox"][2], huella["bbox"][0])
            self.assertGreaterEqual(firma["bbox"][1], 690)
            self.assertLessEqual(firma["bbox"][3], 720)
            self.assertIn("Huella registrada", pagina.get_text())


@override_settings(
    RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA=True,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="rrhh@example.test",
)
class DocumentacionLaboralTests(TestCase):
    def setUp(self):
        carpeta = TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        almacen = FileSystemStorage(location=carpeta.name, base_url="/pruebas/")
        usuarios = get_user_model()
        for modelo, nombre in (
            (usuarios, "firma_digital"), (FirmaRepresentanteLegal, "archivo"),
            (Liquidacion, "archivo_pdf_liquidacion"), (Liquidacion, "pdf_firmado"),
            (ContratoTrabajo, "archivo"), (EntregaDocumentacionLaboral, "ejemplar"),
        ):
            parche = patch.object(modelo._meta.get_field(nombre), "storage", almacen)
            parche.start()
            self.addCleanup(parche.stop)
        self.trabajador = usuarios.objects.create_user(username="trabajador_documental")
        self.admin = usuarios.objects.create_superuser(username="admin_documental")
        self.client.force_login(self.trabajador, backend="django.contrib.auth.backends.ModelBackend")

    def test_acceso_a_mis_autorizaciones_desde_liquidaciones(self):
        url = reverse("rrhh:autorizacion_documental")
        listado = self.client.get(reverse("liquidaciones:listar"))
        self.assertContains(listado, f'href="{url}"')
        self.assertContains(listado, "Mis autorizaciones")
        self.assertContains(self.client.get(url), "Enviar código al correo personal")
        historial = reverse("rrhh:historial_autorizacion_documental", args=[self.trabajador.pk])
        self.assertEqual(self.client.get(historial).status_code, 302)

    def test_listado_liquidaciones_filtra_por_estado_y_periodo(self):
        Liquidacion.objects.create(tecnico=self.trabajador, año=2026, mes=6, firmada=True,
                                   pdf_firmado="junio-firmada.pdf")
        Liquidacion.objects.create(tecnico=self.trabajador, año=2026, mes=10,
                                   archivo_pdf_liquidacion="octubre.pdf")
        url = reverse("liquidaciones:listar")
        firmadas = self.client.get(url, {"estado": "firmadas", "anio": 2026})
        self.assertContains(firmadas, "Junio 2026")
        self.assertContains(firmadas, "Descargar firmada")
        self.assertNotContains(firmadas, "Octubre 2026")
        pendientes = self.client.get(url, {"estado": "pendientes", "mes": 10})
        self.assertContains(pendientes, "Octubre 2026")
        self.assertContains(pendientes, "Firmar liquidación")
        self.assertNotContains(pendientes, "Junio 2026")

    def test_vistas_del_trabajador_con_registros_pendientes(self):
        self.trabajador.roles.add(Rol.objects.get_or_create(nombre="usuario")[0])
        pantallas = (
            ("rrhh:mis_contratos", "Mis contratos y documentos"),
            ("rrhh:mis_fichas_ingreso", "Mi ficha de ingreso"),
            ("rrhh:mis_documentos", "Aún no tienes documentos registrados"),
            ("dashboard:registrar_firma_usuario", "Registrar mi firma"),
            ("rrhh:listar_adelantos_usuario", "Este mes no tienes monto disponible"),
            ("rrhh:ver_cronograma", "Aún no hay un cronograma de pagos publicado"),
        )
        for ruta, texto in pantallas:
            with self.subTest(ruta=ruta):
                self.assertContains(self.client.get(reverse(ruta)), texto)
        self.assertFalse(CronogramaPago.objects.exists())
        CronogramaPago.objects.create(enero_texto="2026-01-20", enero_fecha="2026-01-24")
        cronograma = self.client.get(reverse("rrhh:ver_cronograma"))
        self.assertContains(cronograma, "20/01/2026")
        self.assertContains(cronograma, "24/01/2026")

    def test_menu_administrativo_rrhh_renderiza_con_volver(self):
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        sesion = self.client.session
        sesion["ui_mode"] = "admin"
        sesion.save()
        rutas = (
            "liquidaciones:admin_lista", "rrhh:contratos_trabajo", "rrhh:revisar_todas_vacaciones",
            "rrhh:revisar_pm", "rrhh:revisar_rrhh", "rrhh:listar_fichas_ingreso_admin",
            "rrhh:listado_documentos", "rrhh:cronograma_pago_admin", "rrhh:listar_adelanto_admin",
            "dashboard_admin:listar_feriados", "rrhh:listar_firmas",
            "usuarios:subir_firma_representante",
        )
        for ruta in rutas:
            with self.subTest(ruta=ruta):
                self.assertContains(self.client.get(reverse(ruta)), "Volver")
        self.assertFalse(CronogramaPago.objects.exists())
        self.assertRedirects(
            self.client.get(reverse("rrhh:editar_cronograma", args=[self.trabajador.pk])),
            reverse("rrhh:cronograma_pago_admin"), fetch_redirect_response=False,
        )

    def test_formularios_admin_de_liquidaciones_muestran_selector_y_periodo(self):
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        creacion = self.client.get(reverse("liquidaciones:crear"))
        self.assertContains(creacion, "Adjuntar PDF")
        hoy = timezone.localdate()
        self.assertEqual(creacion.context["form"]["mes"].value(), hoy.month)
        self.assertEqual(creacion.context["form"]["año"].value(), hoy.year)
        carga = self.client.get(reverse("liquidaciones:carga_masiva"))
        self.assertContains(carga, "Adjuntar archivos PDF")
        self.assertContains(carga, 'name="archivos"')

    def test_listado_admin_distingue_entrega_de_firma(self):
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        entregada = Liquidacion.objects.create(
            tecnico=self.trabajador, mes=6, año=2026, archivo_pdf_liquidacion="junio.pdf",
        )
        pendiente = Liquidacion.objects.create(
            tecnico=self.trabajador, mes=10, año=2026, pdf_firmado="octubre-firmada.pdf",
        )
        EntregaDocumentacionLaboral.objects.create(
            trabajador=self.trabajador, autorizado_por=self.admin,
            origen=f"liquidacion:{entregada.pk}", titulo="Liquidación de junio",
            ejemplar="ejemplar.pdf", sha256="0" * 64,
            estado=EntregaDocumentacionLaboral.Estado.PAPEL_ENTREGADO,
        )
        lista = self.client.get(reverse("liquidaciones:admin_lista"))
        self.assertContains(lista, "Entregada", count=1)
        self.assertContains(lista, "Pendiente de entrega", count=1)
        self.assertContains(lista, "modal-eliminar-liquidacion")
        self.assertContains(lista, reverse("liquidaciones:eliminar", args=[entregada.pk]))
        self.assertNotContains(lista, reverse("liquidaciones:eliminar", args=[pendiente.pk]))
        editor = self.client.get(reverse("liquidaciones:editar", args=[entregada.pk]))
        self.assertContains(editor, "Adjuntar PDF original")
        self.assertContains(editor, "Ver PDF original actual")

    def autorizar(self):
        url = reverse("rrhh:autorizacion_documental")
        correo = "trabajador@example.test"
        self.assertEqual(self.client.post(url, {"accion": "enviar_codigo", "correo_personal": correo}).status_code, 302)
        codigo = re.search(r"\b[0-9]{6}\b", mail.outbox[-1].body).group()
        respuesta = self.client.post(url, {"accion": "autorizar", "codigo": codigo})
        self.assertEqual(respuesta.status_code, 200)
        self.assertFalse(AutorizacionDocumentacionLaboral.objects.exists())
        respuesta = self.client.post(url, {"accion": "autorizar", "codigo": codigo, "autorizo": "on"})
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(AutorizacionDocumentacionLaboral.objects.get().correo_personal, correo)
        return correo

    def test_firma_liquidacion_envia_el_pdf_y_registra_huellas(self):
        correo = self.autorizar()
        with fitz.open() as documento:
            documento.new_page()
            original = documento.tobytes()
        imagen = BytesIO()
        Image.new("RGBA", (32, 16), (0, 0, 0, 255)).save(imagen, format="PNG")
        firma = imagen.getvalue()
        self.trabajador.firma_digital.save("firma.png", ContentFile(firma))
        representante = FirmaRepresentanteLegal(fecha_subida=timezone.now())
        representante.archivo.save("firma.png", ContentFile(firma))
        liquidacion = Liquidacion(tecnico=self.trabajador, año=2026, mes=11)
        liquidacion.archivo_pdf_liquidacion.save("noviembre.pdf", ContentFile(original))
        url = reverse("liquidaciones:firmar_liquidacion", args=[liquidacion.pk])
        self.assertRedirects(self.client.get(url), reverse("rrhh:autorizacion_documental"),
                             fetch_redirect_response=False)
        contrato = ContratoTrabajo(tecnico=self.trabajador, fecha_inicio=timezone.localdate())
        contrato.archivo.save("anexo-autorizacion.pdf", ContentFile(original))
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        self.client.post(reverse("rrhh:entrega_contrato", args=[contrato.pk]), {
            "accion": "emitir", "confirmacion": "on",
        })
        respaldo = EntregaDocumentacionLaboral.objects.get(origen=f"contrato:{contrato.pk}")
        self.client.post(reverse("rrhh:historial_autorizacion_documental", args=[self.trabajador.pk]), {
            "respaldo": respaldo.pk, "confirmo_clausula": "on",
        })
        url_respaldo = reverse("rrhh:descargar_ejemplar_laboral", args=[respaldo.pk])
        historial = reverse("rrhh:historial_autorizacion_documental", args=[self.trabajador.pk])
        self.assertContains(self.client.get(historial), url_respaldo)
        self.assertEqual(self.client.post(reverse("rrhh:entrega_liquidacion", args=[liquidacion.pk]), {
            "accion": "emitir", "confirmacion": "on",
        }).status_code, 302)
        liquidacion.refresh_from_db()
        self.assertFalse(liquidacion.firmada)
        self.assertEqual(mail.outbox[-1].attachments[0][1], original)
        clave = Fernet.generate_key().decode()
        self.enterContext(override_settings(RRHH_REGISTRO_HUELLA_HABILITADO=True, RRHH_HUELLA_CLAVE=clave))
        self.assertEqual(self.client.post(reverse("rrhh:registrar_huella", args=[self.trabajador.pk]), {
            "respaldo": respaldo.pk,
            "sistema_captura": "Imagen sintética de prueba",
            "destinatarios": "Trabajador",
            "contacto_derechos": "rrhh@example.test",
            "vence_el": (timezone.localdate() + timezone.timedelta(days=1)).isoformat(),
            "imagen": SimpleUploadedFile("huella-ficticia.png", firma, content_type="image/png"),
            "confirmacion": "on",
        }).status_code, 302)
        self.client.force_login(self.trabajador, backend="django.contrib.auth.backends.ModelBackend")
        self.assertContains(self.client.get(reverse("rrhh:autorizacion_documental")), url_respaldo)
        with closing(self.client.get(url_respaldo)) as copia:
            self.assertEqual(b"".join(copia.streaming_content), original)
        pantalla = self.client.get(url)
        self.assertContains(pantalla, 'Huella registrada en el PDF final')
        self.assertNotContains(pantalla, 'name="confirmo_huella"')
        datos = {"documento": pantalla.context["documento_firma"], "confirmo_firma": "on"}
        with (
            patch("liquidaciones.views.requests.get") as descargar_firma,
            patch("rrhh.entrega_documental.envios_en_segundo_plano.submit") as programar_envio,
        ):
            descargar_firma.return_value.status_code = 200
            descargar_firma.return_value.content = firma
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.post(url, datos).status_code, 302)
        entrega = EntregaDocumentacionLaboral.objects.get(
            origen=f"liquidacion:{liquidacion.pk}", sha256_documento_suscrito=sha256(original).hexdigest(),
        )
        liquidacion.refresh_from_db()
        self.assertTrue(liquidacion.firmada)
        self.assertEqual(entrega.estado, EntregaDocumentacionLaboral.Estado.PENDIENTE)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(programar_envio.call_args.args[1], entrega.pk)
        self.assertEqual(procesar_liquidaciones_pendientes(), 1)
        self.assertEqual(procesar_liquidaciones_pendientes(), 0)
        entrega.refresh_from_db()
        self.assertEqual(entrega.estado, EntregaDocumentacionLaboral.Estado.ENVIADO)
        self.assertEqual(entrega.sha256_documento_suscrito, sha256(original).hexdigest())
        with entrega.ejemplar.open("rb") as archivo:
            self.assertEqual(entrega.sha256, sha256(archivo.read()).hexdigest())
        self.assertEqual(mail.outbox[-1].to, [correo])
        self.assertEqual(sha256(mail.outbox[-1].attachments[0][1]).hexdigest(), entrega.sha256)
        self.assertIn("con autorización firmada en el ejemplar", entrega.declaracion_firma)
        with fitz.open(stream=mail.outbox[-1].attachments[0][1], filetype="pdf") as documento:
            self.assertEqual(len(documento[-1].get_image_info()), 3)
            self.assertIn("Huella registrada", documento[-1].get_text())
        self.assertEqual(self.client.post(url, datos).status_code, 302)
        self.assertEqual(len(mail.outbox), 3)
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        url_entrega = reverse("rrhh:entrega_liquidacion", args=[liquidacion.pk])
        vista_entrega = self.client.get(url_entrega)
        self.assertContains(vista_entrega, "Reenviar copia por correo")
        self.assertNotContains(vista_entrega, "Registrar y entregar ejemplar")
        reenvio = {"accion": "reenviar", "entrega_id": entrega.pk}
        self.assertEqual(self.client.post(url_entrega, reenvio).status_code, 302)
        self.assertEqual(len(mail.outbox), 4)
        self.assertEqual(mail.outbox[-1].attachments, mail.outbox[-2].attachments)
        self.assertEqual(mail.outbox[-1].to, [correo])
        self.assertEqual(EntregaDocumentacionLaboral.objects.filter(origen=entrega.origen).count(), 2)
        self.assertTrue(LogEntry.objects.filter(user=self.admin, object_id=str(entrega.pk)).exists())
        AutorizacionDocumentacionLaboral.objects.create(
            trabajador=self.trabajador, modalidad=AutorizacionDocumentacionLaboral.Modalidad.PAPEL,
        )
        self.assertNotContains(self.client.get(url_entrega), "Reenviar copia por correo")
        self.assertEqual(self.client.post(url_entrega, reenvio).status_code, 302)
        self.assertEqual(len(mail.outbox), 4)

    def test_contrato_en_papel_y_acceso_restringido_al_ejemplar(self):
        self.autorizar()
        self.client.post(reverse("rrhh:autorizacion_documental"), {"accion": "papel"})
        with fitz.open() as documento:
            documento.new_page()
            pdf = documento.tobytes()
        contrato = ContratoTrabajo(tecnico=self.trabajador, fecha_inicio=timezone.localdate())
        contrato.archivo.save("contrato.pdf", ContentFile(pdf))
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        url = reverse("rrhh:entrega_contrato", args=[contrato.pk])
        self.assertEqual(self.client.post(url, {"accion": "emitir", "confirmacion": "on"}).status_code, 302)
        entrega = EntregaDocumentacionLaboral.objects.get()
        self.assertEqual(entrega.estado, EntregaDocumentacionLaboral.Estado.PAPEL)
        self.assertEqual(self.client.post(url, {
            "accion": "papel", "entrega_id": entrega.pk, "constancia": "Recibido en oficina.",
        }).status_code, 302)
        entrega.refresh_from_db()
        self.assertEqual(entrega.estado, EntregaDocumentacionLaboral.Estado.PAPEL_ENTREGADO)
        self.assertEqual(len(mail.outbox), 1)
        self.client.force_login(get_user_model().objects.create_user(username="otro_documental"),
                                backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.client.get(reverse("rrhh:descargar_ejemplar_laboral", args=[entrega.pk])).status_code, 404)

    def test_pantallas_de_firma_y_huella_comparten_navegacion(self):
        self.assertContains(self.client.get(reverse("liquidaciones:registrar_firma")), "Dibujar firma")
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        firma = reverse("rrhh:registrar_firma_admin", args=[self.trabajador.pk])
        huella = reverse("rrhh:registrar_huella", args=[self.trabajador.pk])
        self.assertContains(self.client.get(firma), huella)
        with override_settings(RRHH_REGISTRO_HUELLA_HABILITADO=False):
            respuesta = self.client.get(huella)
            self.assertContains(respuesta, firma)
            self.assertContains(respuesta, "El registro de huellas está desactivado en este entorno.")

    def test_huella_requiere_respaldo_y_se_almacena_cifrada(self):
        clave = Fernet.generate_key()
        url = reverse("rrhh:registrar_huella", args=[self.trabajador.pk])
        with override_settings(RRHH_REGISTRO_HUELLA_HABILITADO=True, RRHH_HUELLA_CLAVE=clave.decode()):
            self.assertEqual(self.client.get(url, HTTP_ACCEPT="application/json").status_code, 403)
            self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
            contrato = ContratoTrabajo(tecnico=self.trabajador, fecha_inicio=timezone.localdate())
            with fitz.open() as documento:
                documento.new_page()
                contrato.archivo.save("autorizacion-ficticia.pdf", ContentFile(documento.tobytes()))
            self.client.post(reverse("rrhh:entrega_contrato", args=[contrato.pk]), {
                "accion": "emitir", "confirmacion": "on",
            })
            respaldo = EntregaDocumentacionLaboral.objects.get()
            imagen = BytesIO()
            Image.new("L", (16, 16), 0).save(imagen, format="PNG")
            datos = {
                "respaldo": respaldo.pk, "sistema_captura": "Escáner de prueba",
                "destinatarios": "Certificador de prueba", "contacto_derechos": "rrhh@example.test",
                "vence_el": "2099-01-01",
            }
            def cargar(**extra):
                return self.client.post(url, {
                    **datos, **extra, "imagen": SimpleUploadedFile("ficticia.png", imagen.getvalue()),
                })
            self.assertEqual(cargar().status_code, 200)
            self.assertFalse(RegistroHuellaLaboral.objects.exists())
            self.assertEqual(cargar(confirmacion="on").status_code, 302)
            registro = RegistroHuellaLaboral.objects.get()
            self.assertEqual(registro.respaldo_id, respaldo.pk)
            self.assertTrue(Fernet(clave).decrypt(bytes(registro.imagen_cifrada)).startswith(b"\x89PNG"))
            historial = reverse("rrhh:historial_autorizacion_documental", args=[self.trabajador.pk])
            listado = self.client.get(reverse("rrhh:listar_firmas"))
            self.assertContains(listado, historial)
            self.assertContains(listado, "Descargar autorización de huella firmada")
            self.assertContains(listado, reverse("rrhh:descargar_ejemplar_laboral", args=[respaldo.pk]))
            respuesta = self.client.get(historial)
            self.assertContains(respuesta, "Descargar autorización firmada de huella")
            self.assertContains(respuesta, reverse("rrhh:descargar_ejemplar_laboral", args=[respaldo.pk]))
            AutorizacionDocumentacionLaboral.objects.create(
                trabajador=self.trabajador,
                modalidad=AutorizacionDocumentacionLaboral.Modalidad.ELECTRONICA,
                respaldo_contractual=respaldo,
            )
            listado = self.client.get(reverse("rrhh:listar_firmas"))
            self.assertContains(listado, "Documentación electrónica y huella")
            url_respaldo = reverse("rrhh:descargar_ejemplar_laboral", args=[respaldo.pk])
            self.assertContains(listado, f'href="{url_respaldo}"', count=1)
            self.assertEqual(self.client.post(url, {"accion": "revocar", "confirmo_revocacion": "on"}).status_code, 302)
            registro.refresh_from_db()
            self.assertEqual(bytes(registro.imagen_cifrada), b"")
            self.assertIsNotNone(registro.revocado_en)
