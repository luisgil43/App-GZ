from django.db import migrations
from django.utils.text import slugify


CATALOGO = [
    ("mantenimiento-integral-de-sitios", [
        "Mantenimiento de sitios", "Desmalezado", "Limpieza y conservación de sitios",
        "Mantenimiento de infraestructura",
    ]),
    ("refuerzo-y-mantenimiento-estructural-de-torres", [
        "Refuerzos estructurales de torres", "Mantenimientos mayores en torres",
        "Pintado de estructuras metálicas", "Cambio de pernos", "Cambio de escaleras",
        "Cambio de plataformas", "Verificación de verticalidad", "Cambio de líneas de vida",
    ]),
    ("inventario-e-implementacion-de-telecomunicaciones", [
        "Inventario de equipos en torres", "Levantamiento de infraestructura", "Registro fotográfico",
        "Implementación de telecomunicaciones",
    ]),
    ("ingenieria-y-diseno-de-redes-de-fibra-optica", [
        "Diseño de redes de fibra óptica", "Ingeniería de redes", "Planificación de infraestructura de fibra óptica",
    ]),
    ("construccion-de-redes-de-fibra-optica", [
        "Construcción de redes de fibra óptica", "Implementación de redes", "Despliegue de infraestructura de fibra óptica",
    ]),
]


def cargar(apps, schema_editor):
    contenido = apps.get_model("pagina_web", "Contenido")
    db = schema_editor.connection.alias
    for categoria, nombres in CATALOGO:
        grupo = contenido.objects.using(db).get(tipo="servicios", slug=categoria)
        for orden, nombre in enumerate(nombres, start=1):
            if slugify(nombre) == categoria:
                continue
            servicio, creado = contenido.objects.using(db).get_or_create(
                tipo="servicios", slug=slugify(nombre),
                defaults={"titulo": nombre, "categoria": grupo.titulo, "orden": 10 + grupo.orden * 20 + orden,
                          "resumen": nombre, "descripcion": grupo.resumen, "estado": "publicado"},
            )
            if creado:
                grupo.servicios.add(servicio)


class Migration(migrations.Migration):
    dependencies = [("pagina_web", "0002_contenido_inicial")]
    operations = [migrations.RunPython(cargar, migrations.RunPython.noop)]
