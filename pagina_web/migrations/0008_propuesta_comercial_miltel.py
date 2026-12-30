from django.db import migrations


SERVICIOS = [
    ("construccion-de-infraestructura", "Construcción de infraestructura", "construccion",
     "Obras, montaje y habilitación de sitios para nuevas instalaciones y ampliaciones de telecomunicaciones.",
     "El alcance de construcción se define según las condiciones del sitio y los requerimientos de la instalación.", ()),
    ("mantenimiento-integral-de-sitios", "Mantenimiento de infraestructura", "mantenimiento",
     "Mantenimiento preventivo y correctivo de sitios, torres e instalaciones asociadas.",
     "Realizamos trabajos de conservación de sitios e infraestructura, como limpieza y control de vegetación, según el alcance acordado.",
     ("mantenimiento-de-sitios", "desmalezado", "limpieza-y-conservacion-de-sitios", "mantenimiento-de-infraestructura")),
    ("refuerzo-y-mantenimiento-estructural-de-torres", "Adecuaciones y refuerzos estructurales", "refuerzos",
     "Intervención de estructuras y componentes de acceso y seguridad.",
     "Según la evaluación técnica, el alcance puede incluir reparación y refuerzo de estructuras, pintura y cambio de pernos, escaleras, plataformas y líneas de vida.",
     ("refuerzos-estructurales-de-torres", "mantenimientos-mayores-en-torres", "pintado-de-estructuras-metalicas",
      "cambio-de-pernos", "cambio-de-escaleras", "cambio-de-plataformas", "cambio-de-lineas-de-vida")),
    ("inventario-e-implementacion-de-telecomunicaciones", "Ingeniería e inspecciones técnicas", "inspecciones",
     "Levantamientos e inspecciones para evaluar infraestructura y planificar intervenciones.",
     "El alcance puede incluir inventario de equipos, registro fotográfico, verificación de verticalidad y documentación técnica.",
     ("inventario-de-equipos-en-torres", "levantamiento-de-infraestructura", "registro-fotografico", "verificacion-de-verticalidad")),
    ("ingenieria-y-diseno-de-redes-de-fibra-optica", "Ingeniería de fibra óptica", "ingenieria-fibra",
     "Diseño y planificación de redes de fibra óptica según el entorno y los requerimientos del proyecto.",
     "El servicio puede incluir levantamiento de información, definición de trazados y preparación de documentación técnica según el alcance contratado.",
     ("diseno-de-redes-de-fibra-optica", "ingenieria-de-redes", "planificacion-de-infraestructura-de-fibra-optica")),
    ("construccion-de-redes-de-fibra-optica", "Implementación de fibra óptica", "implementacion-fibra",
     "Construcción y despliegue de redes de fibra óptica conforme al diseño y al alcance acordado.",
     "La implementación se planifica según las especificaciones del proyecto y las condiciones del entorno.",
     ("implementacion-de-redes", "despliegue-de-infraestructura-de-fibra-optica")),
]


def actualizar(apps, schema_editor):
    db = schema_editor.connection.alias
    contenidos = apps.get_model("pagina_web", "Contenido").objects.using(db)
    configuracion = apps.get_model("pagina_web", "Configuracion").objects.using(db)
    configuracion.filter(pk=1).update(
        marca="Miltel | GZ Services",
        razon_social="GZ Services and Business SpA",
        titulo_inicio="Infraestructura que conecta. Gestión que responde.",
        texto_inicio=("Construimos y mantenemos infraestructura de telecomunicaciones y desarrollamos redes de fibra óptica. "
                      "Combinamos ejecución en terreno y tecnología propia para coordinar los trabajos, dar seguimiento a su avance y organizar los entregables."),
    )
    contenidos.filter(tipo="corporativa", slug="quienes-somos").update(
        resumen="Miltel es el nombre de fantasía de GZ Services and Business SpA, conocida por nuestros clientes como GZ.",
        descripcion=("Nuestra experiencia se concentra en infraestructura de telecomunicaciones. Integramos construcción, "
                     "mantenimiento, adecuaciones estructurales e ingeniería e implementación de redes de fibra óptica.\n\n"
                     "Combinamos trabajo en terreno, coordinación técnica y herramientas digitales propias para planificar "
                     "actividades, seguir su ejecución y documentar cada intervención. Adaptamos el alcance a los requerimientos "
                     "del cliente, con foco en la seguridad, la calidad del trabajo y el cumplimiento de lo acordado."),
    )
    contenidos.filter(tipo="aplicaciones", slug="miltel").update(
        resumen="Usamos Miltel y herramientas propias para conectar el trabajo en terreno con el seguimiento y la preparación de entregables.",
    )
    for orden, (slug, titulo, foto, resumen, descripcion, alcances) in enumerate(SERVICIOS):
        item, _ = contenidos.update_or_create(tipo="servicios", slug=slug, defaults={
            "titulo": titulo, "categoria": titulo, "imagen_inicial": f"pagina_web/servicio-{foto}.webp",
            "resumen": resumen, "descripcion": descripcion, "linea_comercial": True,
            "estado": "publicado", "activo": True, "orden": orden,
        })
        item.servicios.set(contenidos.filter(tipo="servicios", slug__in=alcances))


class Migration(migrations.Migration):
    dependencies = [("pagina_web", "0007_contenido_fotografias_autorizadas_and_more")]
    operations = [migrations.RunPython(actualizar, migrations.RunPython.noop)]
