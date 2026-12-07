import json
from datetime import date
from decimal import Decimal
from io import BytesIO
from urllib.parse import urlencode
from unittest.mock import patch
from tempfile import TemporaryDirectory

from botocore.response import StreamingBody
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile, TemporaryUploadedFile
from django.http import HttpResponse
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from facturacion.models import OrdenCompraFacturacion
from openpyxl import Workbook, load_workbook
from PIL import Image
from usuarios.models import Rol

from .models import (
    EntregableServicio, EvidenciaFoto, FormatoEntregable, RequisitoFoto, ServicioCotizado,
    SesionFotos, SesionFotoTecnico, MonthlyPayment, MontoTecnicoServicio,
)


class MesProduccionCotizacionTests(TestCase):
    def test_admin_solo_cambia_mes_mientras_esta_en_revision(self):
        usuarios = get_user_model()
        admin = usuarios.objects.create_user(username="admin_mes")
        rol, _ = Rol.objects.get_or_create(nombre="admin")
        admin.roles.add(rol)
        tecnico = usuarios.objects.create_user(username="tecnico_mes")
        servicio = ServicioCotizado.objects.create(
            mes_produccion="Diciembre 2026", estado="en_revision_supervisor",
            id_claro="PRUEBA_MES", region="13", id_new="PRUEBA_NEW",
            detalle_tarea="Mantenimiento", monto_cotizado=200000, monto_mmoo=100000,
        )
        servicio.trabajadores_asignados.add(tecnico)
        MontoTecnicoServicio.objects.create(servicio=servicio, tecnico=tecnico, monto=100000)
        cotizacion = ServicioCotizado.objects.filter(pk=servicio.pk)
        datos_originales = cotizacion.values().get()
        url = reverse("operaciones:editar_servicio_cotizado", args=[servicio.pk])
        self.client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
        respuesta = self.client.get(url)
        self.assertContains(respuesta, "Guardar cambios", count=1)
        self.assertNotContains(respuesta, "Guardar mes de producción")
        self.assertContains(respuesta, 'name="detalle_tarea"')
        self.assertContains(respuesta, "Proyecto y actividad")
        self.assertTrue(respuesta.context["form"].fields["detalle_tarea"].disabled)
        self.assertFalse(respuesta.context["form_mes"].fields["mes_produccion"].disabled)
        self.assertContains(self.client.post(url, {"mes_produccion": "Mes inválido"}),
                            "Selecciona un mes de producción válido.")
        self.assertEqual(cotizacion.values().get(), datos_originales)

        respuesta = self.client.post(url, {
            "mes_produccion": "Noviembre 2026",
            "estado": "cotizado", "detalle_tarea": "Otro detalle", "monto_mmoo": "1",
        })
        self.assertRedirects(respuesta, reverse("operaciones:listar_servicios_pm"),
                             fetch_redirect_response=False)
        self.assertEqual(cotizacion.values().get(), {**datos_originales, "mes_produccion": "Noviembre 2026"})
        self.assertEqual(list(servicio.trabajadores_asignados.all()), [tecnico])
        self.assertEqual(servicio.montos_tecnicos.get().monto, Decimal("100000"))

        pm = usuarios.objects.create_user(username="pm_mes")
        rol_pm, _ = Rol.objects.get_or_create(nombre="pm")
        pm.roles.add(rol_pm)
        self.client.force_login(pm, backend="django.contrib.auth.backends.ModelBackend")
        respuesta = self.client.get(url)
        self.assertContains(respuesta, "Guardar cambios", count=1)
        self.assertNotContains(respuesta, "Guardar mes de producción")
        self.assertFalse(respuesta.context["form"].fields["detalle_tarea"].disabled)
        respuesta = self.client.post(url, {
            "mes_produccion": "Octubre 2026", "id_claro": servicio.id_claro,
            "region": servicio.region, "id_new": servicio.id_new,
            "detalle_tarea": "Otro detalle", "monto_cotizado": "200000",
            "monto_mmoo": "100000",
        })
        self.assertRedirects(respuesta, reverse("operaciones:listar_servicios_pm"),
                             fetch_redirect_response=False)
        self.assertEqual(cotizacion.values().get(), {
            **datos_originales, "mes_produccion": "Octubre 2026", "detalle_tarea": "Otro detalle",
        })


class AjusteProduccionMensualTests(TestCase):
    def test_bonos_posteriores_a_la_aprobacion_aparecen_en_ambas_vistas(self):
        usuarios = get_user_model()
        admin = usuarios.objects.create_superuser(username="admin_pagos")
        produccion = ServicioCotizado.objects.create(
            du="00000001", mes_produccion="Noviembre 2026", estado="aprobado_supervisor",
            modalidad_pago_tecnicos="mmoo_cotizacion", monto_cotizado=200000, monto_mmoo=200000,
        )
        pagos = []
        for numero, estado in enumerate(("pending_payment", "approved_user", "paid"), start=1):
            tecnico = usuarios.objects.create_user(username=f"tecnico_pago_{numero}")
            produccion.trabajadores_asignados.add(tecnico)
            MontoTecnicoServicio.objects.create(servicio=produccion, tecnico=tecnico, monto=100000)
            pagos.append(MonthlyPayment.objects.create(
                technician=tecnico, month="2026-11", amount=100000, status=estado,
            ))
            bono = ServicioCotizado.objects.create(
                du=f"{numero + 1:08d}", mes_produccion="Noviembre 2026", estado="ajuste_bono",
                detalle_tarea=f"Bono por trabajo adicional {numero}", monto_cotizado=0, monto_mmoo=30000,
            )
            bono.trabajadores_asignados.add(tecnico)

        with patch("operaciones.views_produccion.timezone.localdate", return_value=date(2027, 1, 10)):
            self.client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
            with CaptureQueriesContext(connection) as consultas:
                respuesta = self.client.get(reverse("operaciones:admin_monthly_payments"))
            self.assertEqual(sum(
                "operaciones_montotecnicoservicio" in consulta["sql"]
                for consulta in consultas
            ), 1)
            self.assertContains(respuesta, "Bono por trabajo adicional 1")
            self.assertContains(respuesta, "Bono por trabajo adicional 2")
            self.assertEqual({p.amount for p in respuesta.context["top"]}, {Decimal("130000")})

            for pago in pagos[:2]:
                estado_original = pago.status
                pago.refresh_from_db()
                self.assertEqual(pago.amount, Decimal("130000"))
                self.assertEqual(pago.status, estado_original)
            pagos[2].refresh_from_db()
            self.assertEqual(pagos[2].amount, Decimal("100000"))

            MonthlyPayment.objects.filter(pk=pagos[0].pk).update(amount=100000)
            self.client.force_login(pagos[0].technician, backend="django.contrib.auth.backends.ModelBackend")
            respuesta = self.client.get(reverse("operaciones:user_monthly_payments"))
            self.assertContains(respuesta, "Bono por trabajo adicional 1")
            self.assertEqual(respuesta.context["mine"][0].display_amount, Decimal("130000"))


@override_settings(DATA_UPLOAD_MAX_NUMBER_FIELDS=1000)
class ConfigurarRequerimientosTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        usuarios = get_user_model().objects
        cls.admin = usuarios.create_superuser(username="admin_requerimientos")
        tecnicos = [usuarios.create_user(username=f"tecnico_{numero}") for numero in range(2)]
        cls.servicio = ServicioCotizado.objects.create(
            mes_produccion="11/2026", detalle_tarea="Mantenimiento", monto_cotizado=0,
        )
        cls.servicio.trabajadores_asignados.add(*tecnicos)
        sesion = SesionFotos.objects.create(servicio=cls.servicio)
        cls.asignaciones = [
            SesionFotoTecnico.objects.create(sesion=sesion, tecnico=tecnico)
            for tecnico in tecnicos
        ]

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        self.token = "a" * 32
        self.client.cookies[settings.CSRF_COOKIE_NAME] = self.token
        self.url = reverse("operaciones:fotos_configurar_requisitos", args=[self.servicio.pk])
        self.destino = reverse("operaciones:listar_servicios_supervisor") + "?page=2"

    def guardar(self, **campos):
        return self.client.post(
            self.url,
            urlencode({"csrfmiddlewaretoken": self.token, "next": self.destino, **campos}, doseq=True),
            content_type="application/x-www-form-urlencoded",
        )

    def test_revision_permite_cargar_y_borrar_evidencias_sin_ser_tecnico(self):
        self.servicio.estado = "aprobado_pendiente"
        self.servicio.save(update_fields=["estado"])
        requisito = RequisitoFoto.objects.create(
            tecnico_sesion=self.asignaciones[0], titulo="Foto de acceso", etapa="antes",
        )
        url = reverse("operaciones:fotos_revisar_sesion", args=[self.servicio.pk])
        foto = BytesIO()
        Image.new("RGB", (20, 20), "blue").save(foto, "PNG")

        with TemporaryDirectory() as carpeta, patch.object(
            EvidenciaFoto._meta.get_field("imagen"), "storage", FileSystemStorage(location=carpeta),
        ):
            for nombre_rol in ("supervisor", "om", "admin"):
                rol, _ = Rol.objects.get_or_create(nombre=nombre_rol)
                operador = get_user_model().objects.create_user(username=f"carga_revision_{nombre_rol}")
                operador.roles.add(rol)
                self.client.force_login(operador, backend="django.contrib.auth.backends.ModelBackend")
                respuesta = self.client.post(url, {
                    "csrfmiddlewaretoken": self.token, "accion": "cargar_foto_requerimiento",
                    "requisito_id": requisito.pk, "nota": "Apoyo desde revisión",
                    "foto": SimpleUploadedFile("foto.png", foto.getvalue(), content_type="image/png"),
                })
                self.assertEqual(respuesta.status_code, 302)
                self.assertTrue(respuesta.url.endswith(f"#admin-requisito-{requisito.pk}"))
                evidencia = EvidenciaFoto.objects.get(cargada_por=operador)
                self.assertEqual(evidencia.requisito_id, requisito.pk)
                self.assertFalse(self.servicio.trabajadores_asignados.filter(pk=operador.pk).exists())
                borrar_url = reverse("operaciones:fotos_borrar_evidencia_supervisor", args=[evidencia.pk])
                revision = self.client.get(url)
                self.assertContains(revision, "Apoyo desde revisión")
                self.assertContains(revision, "Cargada desde revisión por")
                self.assertContains(revision, f'data-action="{borrar_url}?')
                borrado = self.client.post(
                    borrar_url, {"csrfmiddlewaretoken": self.token}, HTTP_ACCEPT="application/json",
                )
                self.assertEqual(borrado.status_code, 200)
                self.assertFalse(EvidenciaFoto.objects.filter(pk=evidencia.pk).exists())

    def test_prepara_requerimientos_antes_de_asignar(self):
        from operaciones.views_fotos import _get_or_create_sesion

        servicio = ServicioCotizado.objects.create(
            mes_produccion="11/2026", detalle_tarea="Mantenimiento", monto_cotizado=0,
            estado="aprobado_pendiente",
        )
        self.url = reverse("operaciones:fotos_configurar_requisitos", args=[servicio.pk])
        respuesta = self.guardar(requerimientos=json.dumps([
            ["", "Foto de acceso", "0", "1", "antes"],
        ]))
        self.assertRedirects(respuesta, self.destino, fetch_redirect_response=False)
        self.assertContains(self.client.get(self.url), "Foto de acceso")
        self.assertFalse(servicio.trabajadores_asignados.exists())
        servicio.trabajadores_asignados.add(self.asignaciones[0].tecnico, self.asignaciones[1].tecnico)

        sesion = _get_or_create_sesion(servicio)
        for asignacion in sesion.asignaciones.all():
            requisito = asignacion.requisitos.get()
            self.assertEqual(requisito.titulo, "Foto de acceso")
            self.assertEqual(requisito.etapa, "antes")

    def test_agregar_fila_a_una_lista_de_200_requerimientos(self):
        for asignacion in self.asignaciones:
            RequisitoFoto.objects.bulk_create([
                RequisitoFoto(
                    tecnico_sesion=asignacion,
                    titulo=f"Foto {orden}",
                    titulo_norm=f"foto {orden}",
                    orden=orden,
                )
                for orden in range(200)
            ])

        originales = list(self.asignaciones[0].requisitos.order_by("orden"))
        filas = [
            [str(requisito.pk), requisito.titulo, str(requisito.orden), "1", ""]
            for requisito in originales
        ]
        filas.append(["", "Medición después de la revisión", "200", "0", "despues"])

        respuesta = self.guardar(requerimientos=json.dumps(filas), proyecto_especial="on")

        self.assertRedirects(respuesta, self.destino, fetch_redirect_response=False)
        for asignacion in self.asignaciones:
            self.assertEqual(asignacion.requisitos.filter(activo=True).count(), 201)
            nuevo = asignacion.requisitos.get(orden=200)
            self.assertEqual(nuevo.titulo, "Medición después de la revisión")
            self.assertEqual(nuevo.etapa, "despues")
            self.assertFalse(nuevo.obligatorio)
        self.assertTrue(self.asignaciones[0].requisitos.filter(pk=originales[0].pk, activo=True).exists())
        self.assertTrue(SesionFotos.objects.get(servicio=self.servicio).proyecto_especial)

    def test_carga_invalida_conserva_los_requerimientos(self):
        requisito = RequisitoFoto.objects.create(
            tecnico_sesion=self.asignaciones[0], titulo="Foto existente", orden=0,
        )
        respuesta = self.guardar(requerimientos='[["campo incompleto"]]')
        self.assertContains(respuesta, "La lista de requerimientos tiene un formato inválido.")
        requisito.refresh_from_db()
        self.assertTrue(requisito.activo)

    def test_formulario_anterior_sigue_guardando(self):
        respuesta = self.guardar(**{
            "id[]": "", "name[]": "Foto inicial", "order[]": "0",
            "mandatory[]": "1", "etapa[]": "antes",
        })
        self.assertRedirects(respuesta, self.destino, fetch_redirect_response=False)
        for asignacion in self.asignaciones:
            self.assertTrue(asignacion.requisitos.filter(titulo="Foto inicial", activo=True).exists())

    def test_papelera_desactiva_equivalentes_y_conserva_evidencia(self):
        primero, segundo = self.asignaciones
        origen = RequisitoFoto.objects.create(tecnico_sesion=primero, titulo="Medición")
        equivalente = RequisitoFoto.objects.create(tecnico_sesion=segundo, titulo="Medicion")
        otro = RequisitoFoto.objects.create(tecnico_sesion=segundo, titulo="Otra foto", orden=4)
        evidencia = EvidenciaFoto.objects.create(
            tecnico_sesion=segundo, requisito=equivalente, imagen="test/existente.jpg",
        )
        url = reverse("operaciones:fotos_quitar_requerimiento", args=[self.servicio.pk, origen.pk])

        self.assertEqual(self.client.get(url).status_code, 405)
        for _ in range(2):
            respuesta = self.client.post(url, HTTP_X_CSRFTOKEN=self.token, HTTP_ACCEPT="application/json")
            self.assertEqual(respuesta.status_code, 200)
            self.assertEqual(respuesta.json(), {"ok": True})

        origen.refresh_from_db()
        equivalente.refresh_from_db()
        otro.refresh_from_db()
        evidencia.refresh_from_db()
        self.assertFalse(origen.activo)
        self.assertFalse(equivalente.activo)
        self.assertTrue(otro.activo)
        self.assertEqual(otro.orden, 4)
        self.assertEqual(evidencia.requisito_id, equivalente.pk)

    def test_papelera_rechaza_un_requerimiento_de_otro_servicio(self):
        otro_servicio = ServicioCotizado.objects.create(
            mes_produccion="11/2026", detalle_tarea="Otro mantenimiento", monto_cotizado=0,
        )
        SesionFotos.objects.create(servicio=otro_servicio)
        requisito = RequisitoFoto.objects.create(
            tecnico_sesion=self.asignaciones[0], titulo="Solo en el servicio original",
        )
        url = reverse("operaciones:fotos_quitar_requerimiento", args=[otro_servicio.pk, requisito.pk])
        respuesta = self.client.post(url, HTTP_X_CSRFTOKEN=self.token, HTTP_ACCEPT="application/json")
        self.assertEqual(respuesta.status_code, 404)
        requisito.refresh_from_db()
        self.assertTrue(requisito.activo)


class EntregableServicioTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(username="admin_entregables")
        cls.tecnico = get_user_model().objects.create_user(username="tecnico_entregables")
        cls.servicio = ServicioCotizado.objects.create(
            mes_produccion="11/2026", detalle_tarea="Mantenimiento", monto_cotizado=0,
            estado="en_progreso",
        )
        cls.otro_servicio = ServicioCotizado.objects.create(
            mes_produccion="11/2026", detalle_tarea="Otro mantenimiento", monto_cotizado=0,
        )

    def setUp(self):
        carpeta = TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        campo = EntregableServicio._meta.get_field("archivo")
        self.assertIs(campo.storage, EvidenciaFoto._meta.get_field("imagen").storage)
        self.almacen = FileSystemStorage(location=carpeta.name)
        parche = patch.object(campo, "storage", self.almacen)
        parche.start()
        self.addCleanup(parche.stop)

        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        self.token = "a" * 32
        self.client.cookies[settings.CSRF_COOKIE_NAME] = self.token
        self.adjuntar = reverse("operaciones:adjuntar_entregable", args=[self.servicio.pk])
        self.revision = reverse("operaciones:fotos_revisar_sesion", args=[self.servicio.pk])

    def subir(self, nombre, contenido, titulo="Informe de cálculo"):
        return self.client.post(self.adjuntar, {
            "titulo": titulo, "archivo": SimpleUploadedFile(nombre, contenido),
            "csrfmiddlewaretoken": self.token,
        }, HTTP_ACCEPT="application/json")

    def asignar_tecnico_en_proceso(self):
        self.servicio.trabajadores_asignados.add(self.tecnico)
        sesion, _ = SesionFotos.objects.get_or_create(servicio=self.servicio)
        return SesionFotoTecnico.objects.create(
            sesion=sesion, tecnico=self.tecnico, estado="en_proceso",
        )

    def test_acta_pendiente_se_genera_con_la_oc_cargada_despues(self):
        ServicioCotizado.objects.filter(pk=self.servicio.pk).update(estado="en_revision_supervisor")
        SesionFotos.objects.create(servicio=self.servicio, estado="en_revision_supervisor")
        generar = reverse("operaciones:generar_acta_proyecto", args=[self.servicio.pk])
        descargar = reverse("operaciones:generar_acta_preview", args=[self.servicio.pk])

        with patch.object(ServicioCotizado._meta.get_field("reporte_fotografico"), "storage", self.almacen), patch.object(
            ServicioCotizado._meta.get_field("acta_aceptacion_pdf"), "storage", self.almacen,
        ), patch("operaciones.views_fotos._bytes_acta_aceptacion", return_value=b"%PDF-1.4") as pdf:
            respuesta = self.client.post(self.revision, {"accion": "aprobar"}, HTTP_X_CSRFTOKEN=self.token)
            self.assertEqual(respuesta.status_code, 302)
            self.servicio.refresh_from_db()
            self.assertEqual(self.servicio.estado, "aprobado_supervisor")
            self.assertTrue(self.servicio.reporte_fotografico)
            self.assertFalse(self.servicio.acta_aceptacion_pdf)
            self.assertContains(self.client.get(self.revision), "Acta pendiente")
            respuesta = self.client.get(self.revision)
            self.assertContains(respuesta, "Generar acta PDF", count=1)
            self.assertNotContains(respuesta, "Descargar acta PDF")
            pdf.assert_not_called()

            OrdenCompraFacturacion.objects.create(du=self.servicio, orden_compra="450001")
            respuesta = self.client.post(generar, HTTP_X_CSRFTOKEN=self.token, HTTP_ACCEPT="application/json")
            self.assertEqual(respuesta.status_code, 409)
            self.assertIn("posición de la OC", respuesta.json()["error"])
            pdf.assert_not_called()

            orden = self.servicio.ordenes_compra.get()
            OrdenCompraFacturacion.objects.filter(pk=orden.pk).update(pos="10", precio_unitario=12, monto=24)
            respuesta = self.client.post(generar, HTTP_X_CSRFTOKEN=self.token, HTTP_ACCEPT="application/json")
            self.assertEqual(respuesta.status_code, 200)
            self.assertEqual(respuesta.json()["descarga"], descargar)
            self.assertRedirects(
                self.client.post(generar, HTTP_X_CSRFTOKEN=self.token), descargar,
                fetch_redirect_response=False,
            )
            self.servicio.refresh_from_db()
            self.assertEqual(self.servicio.estado, "aprobado_supervisor")
            self.assertTrue(self.servicio.acta_aceptacion_pdf)
            respuesta = self.client.get(self.revision)
            self.assertContains(respuesta, "Descargar acta PDF", count=1)
            self.assertNotContains(respuesta, "Generar acta PDF")
            respuesta = self.client.get(descargar)
            self.assertEqual(respuesta.status_code, 200)
            self.assertTrue(respuesta["Content-Disposition"].startswith("attachment;"))
            self.assertEqual(b"".join(respuesta.streaming_content), b"%PDF-1.4")
            pdf.assert_called_once()

            OrdenCompraFacturacion.objects.filter(pk=orden.pk).update(monto=30)
            self.assertContains(self.client.get(self.revision), "Generar acta PDF")
            self.assertRedirects(self.client.get(descargar), self.revision, fetch_redirect_response=False)

            ServicioCotizado.objects.filter(pk=self.otro_servicio.pk).update(estado="en_revision_supervisor")
            SesionFotos.objects.create(servicio=self.otro_servicio, estado="en_revision_supervisor")
            OrdenCompraFacturacion.objects.create(
                du=self.otro_servicio, orden_compra="450002", pos="20", precio_unitario=15, monto=30,
            )
            revision = reverse("operaciones:fotos_revisar_sesion", args=[self.otro_servicio.pk])
            self.assertEqual(self.client.post(revision, {"accion": "aprobar"}, HTTP_X_CSRFTOKEN=self.token).status_code, 302)
            self.otro_servicio.refresh_from_db()
            self.assertEqual(self.otro_servicio.estado, "aprobado_supervisor")
            self.assertTrue(self.otro_servicio.acta_aceptacion_pdf)
            respuesta = self.client.get(revision)
            self.assertContains(respuesta, "Descargar acta PDF", count=1)
            self.assertNotContains(respuesta, "Generar acta PDF")
            self.assertEqual(pdf.call_count, 2)

    def test_guarda_entregables_grandes_con_el_mismo_storage_de_fotos(self):
        tamano = 80 * 1024 * 1024
        with patch.object(self.almacen, "_save", wraps=self.almacen._save) as guardar:
            respuesta = self.subir("informe.xlsx", b"0" * tamano)
        self.assertEqual(respuesta.status_code, 201)
        self.assertIn("informe.xlsx", respuesta.json()["fila"])
        self.assertIsInstance(guardar.call_args.args[1], TemporaryUploadedFile)

        entregable = self.servicio.entregables.get()
        self.assertEqual(entregable.adjuntado_por, self.admin)
        self.assertEqual(entregable.archivo.size, tamano)
        self.assertContains(self.client.get(self.revision), "Informe de cálculo")
        self.servicio.refresh_from_db()
        self.assertEqual(self.servicio.estado, "en_progreso")
        self.assertFalse(self.servicio.reporte_fotografico)

        descarga = reverse("operaciones:descargar_entregable", args=[self.servicio.pk, entregable.pk])
        with patch.object(self.almacen, "url", return_value="https://almacen.example/get") as url:
            self.assertEqual(self.client.get(descarga).json(), {"url": "https://almacen.example/get"})
            self.assertEqual(
                url.call_args.kwargs["parameters"]["ResponseContentDisposition"],
                'attachment; filename="informe.xlsx"',
            )
        otra_descarga = reverse(
            "operaciones:descargar_entregable", args=[self.otro_servicio.pk, entregable.pk],
        )
        self.assertEqual(self.client.get(otra_descarga).status_code, 404)
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.client.get(descarga, HTTP_ACCEPT="application/json").status_code, 403)
        self.assertEqual(self.subir("informe.xlsx", b"datos").status_code, 403)

    def test_rechaza_extensiones_invalidas(self):
        self.assertEqual(self.subir("archivo.exe", b"datos").status_code, 400)
        self.assertFalse(self.servicio.entregables.exists())

    def test_elimina_el_entregable_y_su_archivo_solo_desde_el_du_correcto(self):
        self.assertEqual(self.subir("informe.pdf", b"datos").status_code, 201)
        entregable = self.servicio.entregables.get()
        ruta = entregable.archivo.name
        url = reverse("operaciones:eliminar_entregable", args=[self.servicio.pk, entregable.pk])
        otro_du = reverse("operaciones:eliminar_entregable", args=[self.otro_servicio.pk, entregable.pk])
        headers = {"HTTP_X_CSRFTOKEN": self.token, "HTTP_ACCEPT": "application/json"}

        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(otro_du, **headers).status_code, 404)
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.client.post(url, **headers).status_code, 403)
        self.assertTrue(self.almacen.exists(ruta))
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.client.post(url, **headers).json(), {"ok": True})
        self.assertFalse(self.almacen.exists(ruta))
        self.assertFalse(self.servicio.entregables.exists())

    def test_si_falla_wasabi_conserva_el_entregable_en_la_lista(self):
        self.assertEqual(self.subir("informe.pdf", b"datos").status_code, 201)
        entregable = self.servicio.entregables.get()
        url = reverse("operaciones:eliminar_entregable", args=[self.servicio.pk, entregable.pk])
        with patch.object(self.almacen, "delete", side_effect=OSError("Wasabi no disponible")):
            respuesta = self.client.post(url, HTTP_X_CSRFTOKEN=self.token)
        self.assertEqual(respuesta.status_code, 503)
        self.assertTrue(self.servicio.entregables.filter(pk=entregable.pk).exists())

    def test_admite_archivos_de_ingenieria_en_selector_y_subida(self):
        revision = self.client.get(self.revision)
        self.assertContains(revision, f'accept="{EntregableServicio.extensiones_selector()}"')
        self.assertContains(revision, ", ".join(EntregableServicio.EXTENSIONES_ADMITIDAS).upper())
        for extension in ("DWG", "dxf", "ifc", "rvt", "step", "kmz"):
            with self.subTest(extension=extension):
                respuesta = self.subir(f"Plano.{extension}", b"datos")
                self.assertEqual(respuesta.status_code, 201)
                self.assertIn("Descargar", respuesta.json()["fila"])

    def test_fallo_del_almacen_no_deja_un_entregable_registrado(self):
        with patch.object(self.almacen, "_save", side_effect=OSError("Wasabi no disponible")):
            self.assertEqual(self.subir("informe.xlsx", b"datos").status_code, 503)
        self.assertFalse(self.servicio.entregables.exists())

    def test_visualiza_pdf_con_titulo_amplio_y_enlace_privado(self):
        titulo = "I" * EntregableServicio.TITULO_MAX_LENGTH
        respuesta = self.subir("Informe.PDF", b"%PDF-1.4", titulo=titulo)
        self.assertEqual(respuesta.status_code, 201)
        self.assertIn("Visualizar", respuesta.json()["fila"])
        entregable = self.servicio.entregables.get()
        self.assertEqual(entregable.titulo, titulo)
        self.assertContains(self.client.get(self.revision), 'maxlength="500"')

        visualizar = reverse("operaciones:visualizar_entregable", args=[self.servicio.pk, entregable.pk])
        with patch.object(self.almacen, "url", return_value="https://almacen.example/pdf") as url:
            respuesta = self.client.get(visualizar)
            self.assertRedirects(respuesta, "https://almacen.example/pdf", fetch_redirect_response=False)
            self.assertIn("no-store", respuesta["Cache-Control"])
            parametros = url.call_args.kwargs["parameters"]
            self.assertEqual(parametros["ResponseContentType"], "application/pdf")
            self.assertEqual(parametros["ResponseContentDisposition"], 'inline; filename="Informe.PDF"')

        otro_du = reverse("operaciones:visualizar_entregable", args=[self.otro_servicio.pk, entregable.pk])
        self.assertEqual(self.client.get(otro_du).status_code, 404)
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.client.get(visualizar, HTTP_ACCEPT="application/json").status_code, 403)

    def test_planilla_permite_visualizar_una_hoja_y_conserva_descarga(self):
        libro = Workbook()
        libro.active.title = "Resumen"
        libro.active["A1"] = "Primera hoja"
        hoja = libro.create_sheet("Mediciones")
        hoja["A1"] = "Velocidad del viento"
        hoja["A101"] = "Fuera de la vista previa"
        original = BytesIO()
        libro.save(original)
        libro.close()
        datos = original.getvalue()

        respuesta = self.subir("informe.xlsx", datos)
        self.assertEqual(respuesta.status_code, 201)
        self.assertIn("Visualizar", respuesta.json()["fila"])
        self.assertIn("Descargar", respuesta.json()["fila"])
        entregable = self.servicio.entregables.get()
        visualizar = reverse("operaciones:visualizar_entregable", args=[self.servicio.pk, entregable.pk])
        with patch("operaciones.views_entregables._almacen") as almacen:
            almacen.return_value.connection.meta.client.get_object.return_value = {
                "ContentLength": len(datos),
                "Body": StreamingBody(BytesIO(datos), len(datos)),
            }
            respuesta = self.client.get(visualizar, {"hoja": "Mediciones"})
            almacen.return_value.connection.meta.client.get_object.assert_called_once_with(
                Bucket=almacen.return_value.bucket_name, Key=entregable.archivo.name,
            )

        self.assertContains(respuesta, "Velocidad del viento")
        self.assertNotContains(respuesta, "Primera hoja")
        self.assertNotContains(respuesta, "Fuera de la vista previa")
        self.assertIn("no-store", respuesta["Cache-Control"])

    def test_rechaza_titulos_de_mas_de_500_caracteres(self):
        respuesta = self.subir("informe.pdf", b"datos", titulo="I" * 501)
        self.assertEqual(respuesta.status_code, 400)
        self.assertFalse(self.servicio.entregables.exists())

    def test_formato_del_catalogo_disponible_en_selector_y_perfil(self):
        catalogo = reverse("operaciones:formatos_entregables")
        titulo = "Informe de verticalidad"
        campo = FormatoEntregable._meta.get_field("ejemplo")
        with patch.object(campo, "storage", self.almacen):
            respuesta = self.client.post(catalogo, {
                "csrfmiddlewaretoken": self.token, "nombre": titulo,
                "archivo": SimpleUploadedFile("verticalidad.xlsx", b"plantilla"),
            })
            self.assertRedirects(respuesta, catalogo)
            formato = FormatoEntregable.objects.get(nombre=titulo)
            self.assertTrue(self.almacen.exists(formato.ejemplo.name))
            descarga = reverse("operaciones:descargar_formato_entregable", args=[formato.pk])
            self.assertContains(self.client.get(catalogo), descarga)
            with patch.object(self.almacen, "url", return_value="https://almacen.example/formato"):
                self.assertRedirects(
                    self.client.get(descarga), "https://almacen.example/formato",
                    fetch_redirect_response=False,
                )

        configuracion = reverse("operaciones:fotos_configurar_requisitos", args=[self.servicio.pk])
        self.assertContains(self.client.get(configuracion), f'<option value="{formato.pk}">{titulo}</option>')
        solicitar = reverse("operaciones:solicitar_entregable", args=[self.servicio.pk])
        self.assertEqual(self.client.post(solicitar, {
            "csrfmiddlewaretoken": self.token, "titulo": titulo,
            "instrucciones": "Incluye todas las mediciones.",
            "extensiones": ["pdf", "xlsx"], "obligatorio": "on", "formato": formato.pk,
        }).status_code, 302)
        self.assertEqual(self.servicio.requerimientos_entregables.get().formato, formato)
        sugerencias = reverse("operaciones:sugerir_requerimientos_entregables")
        self.assertEqual(self.client.get(sugerencias, {"q": "verticalidad"}).json()["resultados"], [{
            "titulo": titulo, "instrucciones": "Incluye todas las mediciones.",
            "extensiones": ["pdf", "xlsx"], "obligatorio": True, "formato": formato.pk,
        }])

    def test_ver_y_eliminar_formato_sin_romper_requerimientos(self):
        formato = FormatoEntregable(nombre="Certificado", nombre_original="certificado.pdf")
        campo = FormatoEntregable._meta.get_field("ejemplo")
        with patch.object(campo, "storage", self.almacen):
            formato.ejemplo.save("certificado.pdf", SimpleUploadedFile("certificado.pdf", b"pdf"))
            ruta = formato.ejemplo.name
            ver = reverse("operaciones:ver_formato_entregable", args=[formato.pk])
            eliminar = reverse("operaciones:eliminar_formato_entregable", args=[formato.pk])
            with patch.object(self.almacen, "url", return_value="https://almacen.example/vista") as url:
                self.assertRedirects(self.client.get(ver), "https://almacen.example/vista", fetch_redirect_response=False)
                self.assertTrue(url.call_args.kwargs["parameters"]["ResponseContentDisposition"].startswith("inline"))
            self.assertEqual(self.client.get(eliminar).status_code, 405)
            requisito = self.servicio.requerimientos_entregables.create(titulo="Certificado", formato=formato)
            self.client.post(eliminar, {"csrfmiddlewaretoken": self.token})
            self.assertTrue(FormatoEntregable.objects.filter(pk=formato.pk).exists())
            self.assertTrue(self.almacen.exists(ruta))
            requisito.delete()
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(eliminar, {"csrfmiddlewaretoken": self.token})
            self.assertFalse(FormatoEntregable.objects.filter(pk=formato.pk).exists())
            self.assertFalse(self.almacen.exists(ruta))

    def test_solicitud_documental_y_ejemplo_para_el_tecnico_asignado(self):
        campo = FormatoEntregable._meta.get_field("ejemplo")
        with patch.object(campo, "storage", self.almacen):
            self._verificar_solicitud_documental()

    def _verificar_solicitud_documental(self):
        url = reverse("operaciones:solicitar_entregable", args=[self.servicio.pk])
        respuesta = self.client.post(url, {
            "csrfmiddlewaretoken": self.token, "titulo": "Certificado de montaje",
            "extension": "pdf", "instrucciones": "Incluye la firma del responsable.",
            "ejemplo": SimpleUploadedFile("plantilla.pdf", b"ejemplo"),
        })
        self.assertEqual(respuesta.status_code, 302)
        requisito = self.servicio.requerimientos_entregables.get()
        self.assertEqual(requisito.formato.nombre_original, "plantilla.pdf")
        configuracion = reverse("operaciones:fotos_configurar_requisitos", args=[self.servicio.pk])
        self.assertContains(self.client.get(configuracion), "Certificado de montaje")

        tecnico_rol, _ = Rol.objects.get_or_create(nombre="usuario")
        self.tecnico.roles.add(tecnico_rol)
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        listado = reverse("operaciones:entregables_del_tecnico", args=[self.servicio.pk])
        subir = reverse("operaciones:entregar_requerimiento", args=[self.servicio.pk, requisito.pk])
        ejemplo = reverse("operaciones:ejemplo_entregable", args=[self.servicio.pk, requisito.pk])
        self.assertEqual(self.client.get(listado).status_code, 404)
        self.assertEqual(self.client.get(ejemplo).status_code, 404)
        self.assertEqual(self.client.post(subir, HTTP_X_CSRFTOKEN=self.token).status_code, 404)
        asignacion = self.asignar_tecnico_en_proceso()
        pantalla = reverse("operaciones:fotos_upload", args=[asignacion.pk])
        self.assertContains(self.client.get(pantalla), "Incluye la firma del responsable.")
        self.assertContains(self.client.get(pantalla), 'accept=".pdf"')
        with patch.object(self.almacen, "url", return_value="https://almacen.example/ejemplo"):
            self.assertRedirects(
                self.client.get(ejemplo), "https://almacen.example/ejemplo",
                fetch_redirect_response=False,
            )

        for nombre, estado in (("foto.jpg", 400), ("informe.xlsx", 400), ("certificado.pdf", 201)):
            respuesta = self.client.post(
                subir, {"archivo": SimpleUploadedFile(nombre, b"contenido")},
                HTTP_X_CSRFTOKEN=self.token, HTTP_ACCEPT="application/json",
            )
            self.assertEqual(respuesta.status_code, estado)

        repetida = self.client.post(
            subir, {"archivo": SimpleUploadedFile("duplicado.pdf", b"contenido")},
            HTTP_X_CSRFTOKEN=self.token,
        )
        self.assertEqual(repetida.status_code, 409)
        entregable = self.servicio.entregables.get()
        self.assertEqual(entregable.requerimiento, requisito)
        self.assertEqual(entregable.adjuntado_por, self.tecnico)
        self.assertFalse(RequisitoFoto.objects.exists())
        self.servicio.refresh_from_db()
        self.assertFalse(self.servicio.permitir_archivos_evidencias)

        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        self.assertContains(self.client.get(self.revision), "certificado.pdf")
        otro = reverse("operaciones:solicitar_entregable", args=[self.otro_servicio.pk])
        respuesta = self.client.post(otro, {
            "csrfmiddlewaretoken": self.token, "titulo": "Certificado de otro servicio",
            "extension": "pdf", "formato": requisito.formato_id,
        })
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(self.otro_servicio.requerimientos_entregables.get().formato_id, requisito.formato_id)

    def test_administracion_completa_una_solicitud_y_adjunta_un_archivo_privado(self):
        requisito = self.servicio.requerimientos_entregables.create(titulo="Certificado", extension="pdf")
        sesion = SesionFotos.objects.create(servicio=self.servicio, estado="en_revision_supervisor")
        self.assertContains(self.client.get(self.revision), "1 obligatorios pendientes")
        with patch("operaciones.views_fotos._xlsx_path_reporte_fotografico") as generar:
            respuesta = self.client.post(self.revision, {
                "accion": "aprobar", "csrfmiddlewaretoken": self.token,
            })
        self.assertEqual(respuesta.status_code, 302)
        generar.assert_not_called()
        sesion.refresh_from_db()
        self.assertEqual(sesion.estado, "en_revision_supervisor")

        respuesta = self.client.post(self.adjuntar, {
            "requerimiento": requisito.pk, "archivo": SimpleUploadedFile("certificado.pdf", b"documento"),
            "csrfmiddlewaretoken": self.token,
        })
        self.assertEqual(respuesta.status_code, 201)
        self.assertEqual(respuesta.json()["requerimiento"], requisito.pk)
        self.assertEqual(requisito.entrega.adjuntado_por, self.admin)
        self.assertEqual(self.subir("carta.pdf", b"privado", titulo="Carta interna").status_code, 201)

        rol, _ = Rol.objects.get_or_create(nombre="usuario")
        self.tecnico.roles.add(rol)
        asignacion = self.asignar_tecnico_en_proceso()
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        listado = self.client.get(reverse("operaciones:fotos_upload", args=[asignacion.pk]))
        self.assertContains(listado, "certificado.pdf")
        self.assertNotContains(listado, "Carta interna")

    def test_importacion_mixta_conserva_archivos_anteriores(self):
        self.servicio.trabajadores_asignados.add(self.tecnico)
        importar = reverse("operaciones:fotos_importar_requisitos", args=[self.servicio.pk])
        csv = (
            "name,order,mandatory,etapa,tipo,formato,instrucciones\n"
            "Foto inicial,0,1,antes,foto,,\n"
            "Plano final,1,0,,entregable,dwg,Versión conforme a obra\n"
        ).encode()
        libro = Workbook()
        libro.active.append(["name", "order", "mandatory", "etapa", "tipo", "formato", "instrucciones"])
        libro.active.append(["Certificado", 0, 1, "", "entregable", "pdf", "Firmado"])
        archivo_xlsx = BytesIO()
        libro.save(archivo_xlsx)
        libro.close()
        archivos = (
            SimpleUploadedFile("mixto.csv", csv),
            SimpleUploadedFile("documentos.xlsx", archivo_xlsx.getvalue()),
            SimpleUploadedFile("anterior.csv", b"name,order,mandatory,etapa\nOtra foto,1,1,despues\n"),
        )
        for archivo in archivos:
            vista = self.client.post(importar, {"file": archivo, "csrfmiddlewaretoken": self.token})
            self.assertEqual(vista.status_code, 200)
            respuesta = self.client.post(importar, {
                "accion": "confirmar", "preview_token": vista.context["preview_token"],
                "csrfmiddlewaretoken": self.token,
            })
            self.assertRedirects(
                respuesta,
                reverse("operaciones:fotos_configurar_requisitos", args=[self.servicio.pk]),
                fetch_redirect_response=False,
            )
        plano = self.servicio.requerimientos_entregables.get(titulo="Plano final")
        self.assertEqual(plano.extensiones, ["dwg"])
        self.assertFalse(plano.obligatorio)
        self.assertEqual(plano.instrucciones, "Versión conforme a obra")
        self.assertTrue(self.servicio.requerimientos_entregables.get(titulo="Certificado").obligatorio)
        self.assertEqual(set(RequisitoFoto.objects.values_list("titulo", flat=True)), {"Foto inicial", "Otra foto"})

    def test_sugerencias_y_formatos_multiples_actualizan_la_solicitud_sin_duplicarla(self):
        solicitar = reverse("operaciones:solicitar_entregable", args=[self.servicio.pk])
        catalogo = reverse("operaciones:sugerir_requerimientos_entregables")
        campos = {
            "csrfmiddlewaretoken": self.token, "titulo": "Cálculo estructural",
            "instrucciones": "Adjunta la memoria firmada.", "extensiones": ["pdf", "xlsx"],
            "obligatorio": "on",
        }
        self.assertEqual(self.client.post(solicitar, campos).status_code, 302)
        original = self.servicio.requerimientos_entregables.get()
        sugerencia, = self.client.get(catalogo, {"q": "calculo"}).json()["resultados"]
        self.assertEqual(sugerencia["instrucciones"], "Adjunta la memoria firmada.")
        self.assertEqual(sugerencia["extensiones"], ["pdf", "xlsx"])

        otra_solicitud = reverse("operaciones:solicitar_entregable", args=[self.otro_servicio.pk])
        self.assertEqual(self.client.post(otra_solicitud, campos).status_code, 302)
        campos.update(instrucciones="Adjunta la versión aprobada.", extensiones=["pdf", "dwg"])
        self.assertEqual(self.client.post(solicitar, campos).status_code, 302)
        actualizado = self.servicio.requerimientos_entregables.get()
        self.assertEqual(actualizado.pk, original.pk)
        self.assertEqual(actualizado.extensiones, ["pdf", "dwg"])
        self.assertEqual(self.otro_servicio.requerimientos_entregables.get().extensiones, ["pdf", "xlsx"])
        sugerencia, = self.client.get(catalogo, {"q": "estructural"}).json()["resultados"]
        self.assertEqual(sugerencia["instrucciones"], "Adjunta la versión aprobada.")

        rol, _ = Rol.objects.get_or_create(nombre="usuario")
        self.tecnico.roles.add(rol)
        self.asignar_tecnico_en_proceso()
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        url = reverse("operaciones:entregar_requerimiento", args=[self.servicio.pk, actualizado.pk])
        for extension, codigo in (("xlsx", 400), ("dwg", 201)):
            respuesta = self.client.post(
                url, {"archivo": SimpleUploadedFile(f"calculo.{extension}", b"datos")},
                HTTP_X_CSRFTOKEN=self.token,
            )
            self.assertEqual(respuesta.status_code, codigo)

    def test_quitar_requerimiento_conserva_el_archivo_y_el_nombre_guardado(self):
        solicitud = reverse("operaciones:solicitar_entregable", args=[self.servicio.pk])
        self.client.post(solicitud, {
            "titulo": "Certificado", "extensiones": ["pdf"], "csrfmiddlewaretoken": self.token,
        })
        requisito = self.servicio.requerimientos_entregables.get()
        respuesta = self.client.post(self.adjuntar, {
            "requerimiento": requisito.pk, "archivo": SimpleUploadedFile("certificado.pdf", b"documento"),
            "csrfmiddlewaretoken": self.token,
        })
        self.assertEqual(respuesta.status_code, 201)
        entregable = requisito.entrega
        quitar = reverse("operaciones:quitar_requerimiento_entregable", args=[self.servicio.pk, requisito.pk])
        otro_du = reverse("operaciones:quitar_requerimiento_entregable", args=[self.otro_servicio.pk, requisito.pk])
        self.assertEqual(self.client.get(quitar).status_code, 405)
        self.assertEqual(self.client.post(otro_du, HTTP_X_CSRFTOKEN=self.token).status_code, 404)
        self.assertEqual(self.client.post(quitar, HTTP_X_CSRFTOKEN=self.token).json(), {"ok": True})
        self.assertFalse(self.servicio.requerimientos_entregables.exists())
        entregable.refresh_from_db()
        self.assertIsNone(entregable.requerimiento_id)
        self.assertTrue(self.almacen.exists(entregable.archivo.name))
        catalogo = self.client.get(reverse("operaciones:sugerir_requerimientos_entregables"), {"q": "cert"})
        self.assertEqual(catalogo.json()["resultados"][0]["titulo"], "Certificado")

    def test_tecnico_puede_ver_descargar_eliminar_y_reemplazar_su_entregable(self):
        rol, _ = Rol.objects.get_or_create(nombre="usuario")
        self.tecnico.roles.add(rol)
        asignacion = self.asignar_tecnico_en_proceso()
        requisito = self.servicio.requerimientos_entregables.create(titulo="Certificado", extension="pdf")
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        subir = reverse("operaciones:entregar_requerimiento", args=[self.servicio.pk, requisito.pk])
        cabeceras = {"HTTP_X_CSRFTOKEN": self.token, "HTTP_ACCEPT": "application/json"}
        respuesta = self.client.post(subir, {"archivo": SimpleUploadedFile("uno.pdf", b"uno")}, **cabeceras)
        self.assertEqual(respuesta.status_code, 201)
        self.assertContains(respuesta, "Eliminar", status_code=201)
        entrega = self.servicio.entregables.get()
        ids = [self.servicio.pk, entrega.pk]
        with patch.object(self.almacen, "url", return_value="https://almacen.example/archivo") as url:
            for accion in ("visualizar", "descargar"):
                destino = reverse("operaciones:abrir_entrega_tecnico", args=[*ids, accion])
                self.assertRedirects(
                    self.client.get(destino), "https://almacen.example/archivo", fetch_redirect_response=False,
                )
            self.assertTrue(url.call_args.kwargs["parameters"]["ResponseContentDisposition"].startswith("attachment"))

        quitar = reverse("operaciones:quitar_entrega_tecnico", args=ids)
        asignacion.estado = "en_revision_supervisor"
        asignacion.save(update_fields=["estado"])
        self.assertEqual(self.client.post(quitar, **cabeceras).status_code, 409)
        asignacion.estado = "en_proceso"
        asignacion.save(update_fields=["estado"])
        respuesta = self.client.post(quitar, **cabeceras)
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "data-form-entrega")
        self.assertFalse(self.almacen.exists(entrega.archivo.name))
        reemplazo = self.client.post(subir, {"archivo": SimpleUploadedFile("dos.pdf", b"dos")}, **cabeceras)
        self.assertEqual(reemplazo.status_code, 201)
        self.assertEqual(self.servicio.entregables.get(requerimiento=requisito).nombre_original, "dos.pdf")

    def test_tecnico_no_puede_borrar_archivo_administrativo_ni_abrir_adjuntos_libres(self):
        rol, _ = Rol.objects.get_or_create(nombre="usuario")
        self.tecnico.roles.add(rol)
        self.asignar_tecnico_en_proceso()
        requisito = self.servicio.requerimientos_entregables.create(titulo="Certificado")
        entrega_vinculada = EntregableServicio.objects.create(
            servicio=self.servicio, titulo="Certificado", archivo="certificado.pdf",
            nombre_original="certificado.pdf", requerimiento=requisito, adjuntado_por=self.admin,
        )
        libre = EntregableServicio.objects.create(
            servicio=self.servicio, titulo="Carta interna", archivo="carta.pdf",
            nombre_original="carta.pdf", adjuntado_por=self.admin,
        )
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        quitar = reverse("operaciones:quitar_entrega_tecnico", args=[self.servicio.pk, entrega_vinculada.pk])
        self.assertEqual(self.client.post(quitar, HTTP_X_CSRFTOKEN=self.token).status_code, 404)
        ver = reverse("operaciones:abrir_entrega_tecnico", args=[self.servicio.pk, libre.pk, "visualizar"])
        self.assertEqual(self.client.get(ver).status_code, 404)

    def test_borrado_supervisor_responde_json_y_conserva_archivo_compartido(self):
        asignacion = self.asignar_tecnico_en_proceso()
        ruta = "fotos/compartida.jpg"
        primera = EvidenciaFoto.objects.create(tecnico_sesion=asignacion, imagen=ruta)
        segunda = EvidenciaFoto.objects.create(tecnico_sesion=asignacion, imagen=ruta)
        url = reverse("operaciones:fotos_borrar_evidencia_supervisor", args=[primera.pk])
        campo = EvidenciaFoto._meta.get_field("imagen")
        with patch.object(campo, "storage", self.almacen), patch.object(self.almacen, "delete") as borrar:
            respuesta = self.client.post(url, HTTP_X_CSRFTOKEN=self.token, HTTP_ACCEPT="application/json")
            borrar.assert_not_called()
        self.assertEqual(respuesta.json(), {"ok": True})
        self.assertFalse(EvidenciaFoto.objects.filter(pk=primera.pk).exists())
        self.assertTrue(EvidenciaFoto.objects.filter(pk=segunda.pk).exists())

    def test_fotos_extra_dependen_de_proyecto_especial_sin_bloquear_las_etapas(self):
        rol, _ = Rol.objects.get_or_create(nombre="usuario")
        self.tecnico.roles.add(rol)
        asignacion = self.asignar_tecnico_en_proceso()
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        pantalla = reverse("operaciones:fotos_upload", args=[asignacion.pk])
        camara = reverse("operaciones:fotos_camera_take", args=[asignacion.pk])
        ajax = reverse("operaciones:fotos_upload_ajax", args=[asignacion.pk])
        presign = reverse("operaciones:fotos_presign", args=[asignacion.pk])
        finalizar = reverse("operaciones:fotos_finalize", args=[asignacion.pk])
        cabeceras = {"HTTP_X_CSRFTOKEN": self.token, "HTTP_ACCEPT": "application/json"}
        self.servicio.permitir_archivos_evidencias = True
        self.servicio.save(update_fields=["permitir_archivos_evidencias"])

        self.assertNotContains(self.client.get(pantalla), "Fotos Extra")
        self.assertContains(self.client.get(camara), "const especial = false")
        datos = {"lat": "-33", "lng": "-70", "acc": "5", "client_taken_at": timezone.now().isoformat()}
        for ruta, campos in (
            (camara, datos), (ajax, {}),
            (presign, {"filename": "extra.jpg", "size_bytes": "200"}),
            (finalizar, {"key": settings.DIRECT_UPLOADS_SAFE_PREFIX + "extra.jpg"}),
        ):
            respuesta = self.client.post(ruta, campos, **cabeceras)
            self.assertEqual(respuesta.status_code, 400)
            self.assertIn("proyectos especiales", respuesta.json()["error"])
        respuesta = self.client.post(pantalla, {"csrfmiddlewaretoken": self.token})
        self.assertRedirects(respuesta, pantalla, fetch_redirect_response=False)

        imagen = BytesIO()
        Image.new("RGB", (12, 12), "white").save(imagen, format="JPEG")
        campo = EvidenciaFoto._meta.get_field("imagen")
        almacen = FileSystemStorage(location=self.almacen.location, allow_overwrite=True)
        with patch.object(campo, "storage", almacen):
            rutas = set()
            for etapa in ("antes", "durante", "despues"):
                requisito = RequisitoFoto.objects.create(
                    tecnico_sesion=asignacion, titulo=f"Foto {etapa}", etapa=etapa,
                )
                respuesta = self.client.post(camara, {
                    **datos, "req_id": requisito.pk,
                    "imagen": SimpleUploadedFile("captura.jpg", imagen.getvalue(), content_type="image/jpeg"),
                }, **cabeceras)
                self.assertEqual(respuesta.status_code, 200)
                rutas.add(requisito.evidencias.get().imagen.name)
            self.assertEqual(len(rutas), 3)
            self.assertTrue(all(almacen.exists(ruta) for ruta in rutas))
            asignacion.sesion.proyecto_especial = True
            asignacion.sesion.save(update_fields=["proyecto_especial"])
            self.assertContains(self.client.get(pantalla), "Fotos Extra")
            self.assertContains(self.client.get(camara), "const especial = true")
            respuesta = self.client.post(camara, {
                **datos, "titulo_manual": "Foto adicional",
                "imagen": SimpleUploadedFile("extra.jpg", imagen.getvalue(), content_type="image/jpeg"),
            }, **cabeceras)
            self.assertEqual(respuesta.status_code, 200)
        self.assertTrue(asignacion.evidencias.filter(requisito__isnull=True, titulo_manual="Foto adicional").exists())

    def test_miniatura_de_requerimiento_compartida_solo_con_el_equipo_asignado(self):
        rol, _ = Rol.objects.get_or_create(nombre="usuario")
        self.tecnico.roles.add(rol)
        asignacion = self.asignar_tecnico_en_proceso()
        companero = get_user_model().objects.create_user(username="companero_miniatura")
        companero.roles.add(rol)
        self.servicio.trabajadores_asignados.add(companero)
        otra_asignacion = SesionFotoTecnico.objects.create(
            sesion=asignacion.sesion, tecnico=companero, estado="en_proceso",
        )
        propio = RequisitoFoto.objects.create(tecnico_sesion=asignacion, titulo="Mállá", etapa="despues")
        equivalente = RequisitoFoto.objects.create(tecnico_sesion=otra_asignacion, titulo="Malla", etapa="despues")
        evidencia = EvidenciaFoto.objects.create(
            tecnico_sesion=otra_asignacion, requisito=equivalente, imagen="fotos/compartida.jpg",
            nota="Verificar la malla antes del cierre.",
        )
        pantalla = reverse("operaciones:fotos_upload", args=[asignacion.pk])
        estado = reverse("operaciones:fotos_status_json", args=[asignacion.pk])
        foto = reverse("operaciones:foto_de_requerimiento", args=[evidencia.pk])

        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")
        respuesta = self.client.get(pantalla)
        self.assertContains(respuesta, "Buscar requerimiento")
        self.assertContains(respuesta, f'src="{foto}"')
        self.assertContains(respuesta, evidencia.nota)
        self.assertIn(
            {
                "id": propio.pk, "global_done": True, "foto_id": evidencia.pk,
                "foto_nota": evidencia.nota, "puede_editar_nota": False,
            },
            self.client.get(estado).json()["requisitos"],
        )
        with patch.object(EvidenciaFoto._meta.get_field("imagen"), "storage", self.almacen):
            self.assertRedirects(self.client.get(foto), "/media/fotos/compartida.jpg", fetch_redirect_response=False)

        evidencia.ubicacion_referencia = {
            "latitud": "-26.327583", "longitud": "-70.620211", "direccion": "Chañaral",
        }
        evidencia.save(update_fields=["ubicacion_referencia"])
        with patch("operaciones.views_fotos._respuesta_foto_con_sello") as generar_sello:
            generar_sello.return_value = HttpResponse(b"foto sellada", content_type="image/jpeg")
            self.assertEqual(self.client.get(foto).content, b"foto sellada")
            generar_sello.assert_called_once_with(evidencia)

        self.servicio.trabajadores_asignados.remove(self.tecnico)
        self.assertEqual(self.client.get(foto).status_code, 404)
        self.assertEqual(self.client.get(estado).status_code, 404)

    def test_editar_nota_respeta_autoria_y_estado(self):
        rol, _ = Rol.objects.get_or_create(nombre="usuario")
        self.tecnico.roles.add(rol)
        asignacion = self.asignar_tecnico_en_proceso()
        requisito = RequisitoFoto.objects.create(tecnico_sesion=asignacion, titulo="Malla")
        foto = EvidenciaFoto.objects.create(
            tecnico_sesion=asignacion, requisito=requisito, imagen="malla.jpg",
        )
        url = reverse("operaciones:fotos_editar_nota")
        self.client.force_login(self.tecnico, backend="django.contrib.auth.backends.ModelBackend")

        def editar(modo, nota):
            return self.client.post(url, {"foto_id": foto.pk, "modo": modo, "nota": nota},
                                    HTTP_X_CSRFTOKEN=self.token, HTTP_ACCEPT="application/json")

        pantalla = reverse("operaciones:fotos_upload", args=[asignacion.pk])
        self.assertContains(self.client.get(pantalla), "Completado")
        self.assertEqual(editar("tecnico", "Nota del técnico").json()["nota"], "Nota del técnico")

        ServicioCotizado.objects.filter(pk=self.servicio.pk).update(estado="en_revision_supervisor")
        self.assertEqual(editar("admin", "Intento tras el envío").status_code, 409)
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(editar("admin", "Nota revisada").json()["nota"], "Nota revisada")
        ServicioCotizado.objects.filter(pk=self.servicio.pk).update(estado="aprobado_supervisor")
        self.assertEqual(editar("admin", "Intento tras la aprobación").status_code, 409)
        foto.refresh_from_db()
        self.assertEqual(foto.nota, "Nota revisada")
        self.assertEqual(foto.imagen.name, "malla.jpg")

    def test_reporte_fotografico_destaca_la_nota_junto_a_la_foto(self):
        asignacion = self.asignar_tecnico_en_proceso()
        titulo = "Detalle de Fijación de Malla Acmafor con Remache a poste Metálico Ejemplo (1)"
        requisito = RequisitoFoto.objects.create(tecnico_sesion=asignacion, titulo=titulo, orden=0)
        evidencia = EvidenciaFoto.objects.create(
            tecnico_sesion=asignacion, requisito=requisito, imagen="fotos/malla.jpg",
            nota="Malla revisada.\n" + "Detalle de la inspección. " * 12,
        )
        EvidenciaFoto.objects.create(tecnico_sesion=asignacion, imagen="fotos/segunda.jpg")
        with patch("operaciones.views_fotos._wb_from_template", side_effect=Workbook), patch(
            "operaciones.views_fotos._tmp_jpeg_from_evidencia_reporte", side_effect=FileNotFoundError,
        ):
            parcial = self.client.get(reverse("operaciones:generar_reporte_parcial_proyecto", args=[self.servicio.pk]))
            self.assertEqual(parcial.status_code, 200)
            libro_parcial = load_workbook(BytesIO(b"".join(parcial.streaming_content)))
            self.addCleanup(libro_parcial.close)
            self.assertIn(
                f"Nota: {evidencia.nota.strip()}",
                (celda.value for fila in libro_parcial["Fotografias"] for celda in fila),
            )
            ServicioCotizado.objects.filter(pk=self.servicio.pk).update(
                estado="aprobado_supervisor", reporte_fotografico="reportes/anterior.xlsx",
            )
            evidencia.nota += "Nota agregada después de generar el archivo."
            evidencia.save(update_fields=["nota"])
            respuesta = self.client.get(reverse("operaciones:descargar_reporte_final_proyecto", args=[self.servicio.pk]))
            self.assertEqual(respuesta.status_code, 200)

        libro = load_workbook(BytesIO(b"".join(respuesta.streaming_content)))
        self.addCleanup(libro.close)
        hoja = libro["Fotografias"]
        for hoja_titulos in (libro_parcial["Fotografias"], hoja):
            encabezado = hoja_titulos["A3"]
            self.assertEqual(" ".join(encabezado.value.splitlines()), titulo)
            self.assertIn("\n", encabezado.value)
            self.assertTrue(encabezado.alignment.wrap_text)
            self.assertGreaterEqual(hoja_titulos.row_dimensions[3].height, 38)
            self.assertEqual(hoja_titulos["C3"].value, "Extra")
        celda = next(celda for fila in hoja for celda in fila if celda.value == f"Nota: {evidencia.nota.strip()}")
        self.assertTrue(celda.font.bold)
        self.assertTrue(celda.alignment.wrap_text)
        self.assertGreater(hoja.row_dimensions[celda.row].height, 30)


class ProduccionCoordinacionTests(TestCase):
    def test_tarifa_congelada_revision_independiente_y_pago(self):
        from facturacion.models import Proyecto
        from usuarios.models import Notificacion
        from .models import ActividadProyecto, ProduccionCoordinacion, TarifaCoordinacion
        from .views_produccion import _sync_monthly_totals

        usuarios = get_user_model().objects
        admin = usuarios.create_superuser(username="admin_coord")
        coordinador = usuarios.create_user(username="coord", first_name="Leyzmar David", last_name="Suarez Quevedo")
        coordinador.roles.add(Rol.objects.get(nombre="coordinador"))
        tecnico = usuarios.create_user(username="tec_coord")
        proyecto = Proyecto.objects.create(nombre="Mantenimiento Sites")
        actividad = ActividadProyecto.objects.create(proyecto=proyecto, nombre="Correctivo")
        TarifaCoordinacion.objects.create(actividad=actividad, vigente_desde=date(2020, 1, 1), valor=15000)
        servicio = ServicioCotizado.objects.create(
            proyecto=proyecto, actividad=actividad, mes_produccion="2026-11",
            detalle_tarea="Correctivo", estado="en_progreso", monto_cotizado=50000, id_claro="08_847",
            modalidad_pago_tecnicos="mmoo_cotizacion",
        )
        servicio.trabajadores_asignados.add(tecnico)
        MontoTecnicoServicio.objects.create(servicio=servicio, tecnico=tecnico, monto=20000)
        self.client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
        asignacion = reverse("operaciones:asignar_cotizacion", args=[servicio.pk])
        revision = reverse("operaciones:produccion_admin") + "?vista=coordinacion"
        propia = reverse("operaciones:produccion_tecnico") + "?vista=coordinacion"
        tarifas = reverse("operaciones:administrar_tarifas") + "?vista=coordinacion"
        self.assertContains(self.client.get(tarifas), "Configurar tarifa de coordinación")
        self.assertContains(self.client.get(tarifas), "panelMesTarifas")
        otra_actividad = ActividadProyecto.objects.create(
            proyecto=Proyecto.objects.create(nombre="Otro proyecto"), nombre="Inspección",
        )
        campos = {"proyecto": proyecto.pk, "actividad": otra_actividad.pk, "vigente_desde": "2099-02", "valor": "31000"}
        self.assertContains(self.client.post(tarifas, campos), "Selecciona una actividad del proyecto elegido.")
        self.assertEqual(self.client.post(tarifas, {**campos, "actividad": actividad.pk}).status_code, 302)
        self.assertTrue(TarifaCoordinacion.objects.filter(actividad=actividad, vigente_desde=date(2099, 2, 1)).exists())
        self.assertContains(self.client.get(revision), "Producción de coordinación")
        self.assertContains(self.client.get(revision), "Exportar a Excel")
        self.assertContains(self.client.get(asignacion), "Coordinador del servicio")
        self.assertEqual(self.client.post(asignacion, {
            "guardar_solo_coordinacion": "1", "coordinador": coordinador.pk,
        }).status_code, 302)
        for vista, clave in (("listar_servicios_pm", "13"), ("listar_servicios_supervisor", "12")):
            respuesta = self.client.get(
                reverse(f"operaciones:{vista}"), {"excel_filters": json.dumps({clave: ["Leyzmar Suarez"]})},
            )
            self.assertContains(respuesta, f'data-excel-key="{clave}"')
            self.assertContains(respuesta, "COORDINADOR")
            self.assertContains(respuesta, "Leyzmar Suarez")
            self.assertContains(respuesta, f"DU{servicio.du}")
            sin_coincidencia = self.client.get(
                reverse(f"operaciones:{vista}"), {"excel_filters": json.dumps({clave: ["otra persona"]})},
            )
            self.assertNotContains(sin_coincidencia, f"DU{servicio.du}")
        ruta_produccion = reverse("operaciones:produccion_admin")
        for filtros in ({"du": f"DU{servicio.du}"}, {"id_claro": "08_84"}, {"mes": "2026-11"}):
            respuesta = self.client.get(ruta_produccion, {"vista": "coordinacion", **filtros})
            self.assertContains(respuesta, "coord-calendario")
            self.assertEqual([registro.servicio_id for registro in respuesta.context["lineas"]], [servicio.pk])
        respuesta = self.client.get(ruta_produccion, {"vista": "coordinacion", "id_claro": "99_999"})
        self.assertFalse(respuesta.context["lineas"].exists())
        linea = ProduccionCoordinacion.objects.get(servicio=servicio)
        exportacion = self.client.get(revision + "&exportar=1&id_claro=08_847")
        self.assertEqual(exportacion.status_code, 200)
        with BytesIO(exportacion.content) as archivo:
            libro = load_workbook(archivo, read_only=True)
            encabezados, fila = list(libro.active.values)
            self.assertEqual(fila[encabezados.index("Tarifa (CLP)")], 15000)
            self.assertEqual(fila[encabezados.index("Estado")], "Esperando aprobación técnica")
            libro.close()
        self.assertEqual(linea.valor, Decimal("15000"))
        TarifaCoordinacion.objects.create(actividad=actividad, vigente_desde=date(2020, 2, 1), valor=22000)
        self.client.post(asignacion, {"guardar_solo_coordinacion": "1", "coordinador": coordinador.pk})
        datos = {"lineas": [linea.pk], "decision": "aprobar", "descuento": "2500", "motivo": "Seguimiento incompleto"}
        self.assertContains(self.client.post(revision, datos), "Selecciona servicios pendientes")
        self.client.force_login(coordinador, backend="django.contrib.auth.backends.ModelBackend")
        personal = self.client.get(propia)
        self.assertContains(personal, servicio.du)
        self.assertContains(personal, "Esperando aprobación técnica")
        self.assertContains(personal, "$0 CLP")
        self.client.get(reverse("operaciones:user_monthly_payments"))
        self.assertFalse(MonthlyPayment.objects.filter(concepto="coordinacion").exists())
        self.client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
        servicio.estado = "aprobado_supervisor"
        servicio.save(update_fields=["estado"])
        exportacion = self.client.get(reverse("operaciones:exportar_servicios_supervisor"))
        self.assertEqual(exportacion.status_code, 200)
        libro = load_workbook(BytesIO(exportacion.content), read_only=True)
        encabezados, fila = list(libro.active.values)
        self.assertEqual(fila[encabezados.index("Coordinador")], "Leyzmar Suarez")
        libro.close()
        self.assertContains(self.client.post(revision, {**datos, "motivo": ""}), "Indica el motivo")
        self.assertEqual(self.client.post(revision, datos).status_code, 302)
        self.assertTrue(Notificacion.objects.filter(usuario=coordinador, mensaje__contains="Seguimiento incompleto").exists())
        self.assertFalse(MonthlyPayment.objects.filter(concepto="coordinacion").exists())

        self.client.force_login(tecnico, backend="django.contrib.auth.backends.ModelBackend")
        vista_tecnica = reverse("operaciones:produccion_tecnico")
        self.assertRedirects(self.client.get(propia), vista_tecnica)
        self.assertNotContains(self.client.get(vista_tecnica), "Servicios realizados")
        segunda = ServicioCotizado.objects.create(
            mes_produccion="Noviembre 2026", detalle_tarea="Segunda visita",
            monto_cotizado=50000, estado="aprobado_supervisor", modalidad_pago_tecnicos="mmoo_cotizacion",
        )
        segunda.trabajadores_asignados.add(tecnico)
        MontoTecnicoServicio.objects.create(servicio=segunda, tecnico=tecnico, monto=15000)
        mensual = self.client.get(vista_tecnica, {"mes_produccion": "2026-11"})
        self.assertContains(mensual, "Segunda visita")
        self.assertEqual(len(mensual.context["pagina"]), 1)
        grupo = mensual.context["pagina"].object_list[0]
        self.assertEqual(len(grupo["filas"]), 2)
        self.assertEqual(grupo["total"], Decimal("35000"))
        self.client.post(propia, {"lineas": [linea.pk]})
        self.assertFalse(MonthlyPayment.objects.filter(concepto="coordinacion").exists())
        self.client.force_login(coordinador, backend="django.contrib.auth.backends.ModelBackend")
        self.assertContains(self.client.get(vista_tecnica), "Servicios realizados")
        produccion = self.client.get(propia)
        self.assertContains(produccion, "Seguimiento incompleto")
        self.assertNotContains(produccion, "Aceptar producción seleccionada")
        self.assertEqual(self.client.post(propia, {"lineas": [linea.pk]}).status_code, 405)
        pagos = reverse("operaciones:user_monthly_payments")
        self.assertContains(self.client.get(pagos), 'name="monto_confirmado" value="12500.00"')
        self.client.get(pagos)
        pago = MonthlyPayment.objects.get(concepto="coordinacion")
        self.assertEqual(pago.amount, Decimal("12500"))
        self.assertEqual(pago.status, "pending_user")
        aprobar = reverse("operaciones:user_approve_monthly", args=[pago.pk])
        self.client.post(aprobar, {"monto_confirmado": "10000.00"})
        pago.refresh_from_db()
        self.assertEqual(pago.status, "pending_user")
        self.client.post(aprobar, {"monto_confirmado": "12500.00"})
        pago.refresh_from_db()
        self.assertEqual(pago.status, "pending_payment")
        linea.refresh_from_db()
        self.assertEqual(linea.pago_id, pago.pk)
        self.assertEqual(linea.estado, ProduccionCoordinacion.Estado.ACEPTADA)
        _sync_monthly_totals(pago.month, importes=[(servicio, coordinador.pk, Decimal("20000"))])
        self.assertEqual(MonthlyPayment.objects.get(concepto="tecnica").amount, Decimal("20000"))
        pago.refresh_from_db()
        self.assertEqual(pago.amount, Decimal("12500"))
        self.assertEqual(self.client.post(reverse("operaciones:confirm_receipt_monthly", args=[pago.pk])).status_code, 403)


class ProteccionTarifaActividadTests(TestCase):
    def test_edicion_y_eliminacion_solo_para_tarifas_sin_uso(self):
        from facturacion.models import Proyecto
        from .models import ActividadProyecto, TarifaActividadTecnico
        from .services.tarifas import obtener_tarifa_actividad_tecnico

        usuarios = get_user_model().objects
        admin = usuarios.create_superuser(username="admin_tarifa")
        tecnico = usuarios.create_user(username="tec_tarifa")
        tecnico.roles.add(Rol.objects.get_or_create(nombre="usuario")[0])
        actividad = ActividadProyecto.objects.create(
            proyecto=Proyecto.objects.create(nombre="Mantenimiento"), nombre="Inspección",
        )
        tarifa = TarifaActividadTecnico.objects.create(
            actividad=actividad, tecnico=tecnico, mes_vigencia="2026-11", monto=10000,
        )
        self.client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
        url_editar = reverse("operaciones:administrar_tarifas")
        url_eliminar = reverse("operaciones:eliminar_tarifa_actividad", args=[tarifa.pk])
        cambios = {"tipo_formulario": "editar_tarifa_actividad", "tarifa_id": tarifa.pk, "monto": "12000"}
        self.client.post(url_editar, cambios)
        tarifa.refresh_from_db()
        self.assertEqual(tarifa.monto, Decimal("12000"))
        self.assertEqual(obtener_tarifa_actividad_tecnico(actividad, tecnico, "2026-11"), Decimal("12000"))
        self.client.post(url_editar, {**cambios, "monto": "13000"})
        self.client.post(url_eliminar)
        tarifa.refresh_from_db()
        self.assertTrue(tarifa.utilizada)
        self.assertEqual(tarifa.monto, Decimal("12000"))

        nueva = TarifaActividadTecnico.objects.create(
            actividad=actividad, tecnico=tecnico, mes_vigencia="2026-12", monto=14000,
        )
        self.client.post(reverse("operaciones:eliminar_tarifa_actividad", args=[nueva.pk]))
        self.assertFalse(TarifaActividadTecnico.objects.filter(pk=nueva.pk).exists())
