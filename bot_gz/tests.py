from django.contrib.auth import get_user_model
from django.test import TestCase

from operaciones.models import ServicioCotizado, SitioMovil
from usuarios.models import Rol

from .services import _handler_info_sitio_id_claro


class PermisosConsultaSitiosTests(TestCase):
    def setUp(self):
        self.persona = get_user_model().objects.create_user(username="consulta_sitios")
        self.persona.roles.add(Rol.objects.get_or_create(nombre="usuario")[0])
        SitioMovil.objects.create(id_sites="CL-08-00307-01", id_claro="08_307", nombre="Sitio de prueba")

    def consultar(self):
        return _handler_info_sitio_id_claro("información del sitio 08_307", self.persona)

    def test_usuario_solo_puede_consultar_sitios_asignados(self):
        self.assertIn("No tienes una asignación autorizada", self.consultar())
        servicio = ServicioCotizado.objects.create(id_claro="08_307", monto_cotizado=0)
        servicio.trabajadores_asignados.add(self.persona)
        self.assertIn("Sitio de prueba", self.consultar())

    def test_roles_operativos_consultan_sitios_sin_asignacion(self):
        for nombre in ("supervisor", "pm", "coordinador", "admin"):
            with self.subTest(rol=nombre):
                rol, _ = Rol.objects.get_or_create(nombre=nombre)
                self.persona.roles.add(rol)
                self.assertIn("Sitio de prueba", self.consultar())
                self.persona.roles.remove(rol)
