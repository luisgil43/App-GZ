from django.db import migrations
from django.utils.text import slugify


SERVICIOS = [
    ("Mantenimiento integral de sitios", "Mantenimiento y conservación de sitios de telecomunicaciones.",
     "Mantenimiento de sitios e infraestructura, desmalezado, limpieza y conservación."),
    ("Refuerzo y mantenimiento estructural de torres", "Intervenciones sobre estructuras metálicas y sistemas de acceso.",
     "Refuerzos, mantenimientos mayores, pintado de estructuras metálicas, cambio de pernos, escaleras, plataformas y líneas de vida, y verificación de verticalidad."),
    ("Inventario e implementación de telecomunicaciones", "Levantamiento y registro de infraestructura y equipos.",
     "Inventario de equipos en torres, levantamiento de infraestructura, registro fotográfico e implementación de telecomunicaciones."),
    ("Ingeniería y diseño de redes de fibra óptica", "Ingeniería y planificación de redes de fibra óptica.",
     "Diseño de redes de fibra óptica, ingeniería de redes y planificación de infraestructura."),
    ("Construcción de redes de fibra óptica", "Implementación y despliegue de redes de fibra óptica.",
     "Construcción de redes de fibra óptica, implementación de redes y despliegue de infraestructura."),
]


def cargar(apps, schema_editor):
    contenido = apps.get_model("pagina_web", "Contenido")
    config = apps.get_model("pagina_web", "Configuracion")
    db = schema_editor.connection.alias
    config.objects.using(db).get_or_create(pk=1, defaults={
        "seo_descripcion": "Ingeniería de telecomunicaciones, mantenimiento de torres y redes de fibra óptica en Chile.",
    })

    def crear(tipo, titulo, **datos):
        return contenido.objects.using(db).get_or_create(
            tipo=tipo, slug=slugify(titulo), defaults={"titulo": titulo, "estado": "publicado", **datos}
        )

    servicios = []
    for orden, (titulo, resumen, descripcion) in enumerate(SERVICIOS):
        servicio, _ = crear("servicios", titulo, orden=orden, categoria=titulo, resumen=resumen,
                            descripcion=descripcion, destacado=True)
        servicios.append(servicio)
    for orden, (titulo, logo, relacionados) in enumerate([
        ("SITES Chile", "sites", servicios[:3]),
        ("Dominion", "dominion", servicios[3:]),
        ("Grupo Lari", "lari", servicios[3:]),
    ]):
        cliente, nuevo = crear("clientes", titulo, imagen_inicial=f"pagina_web/{logo}.webp", orden=orden,
                               destacado=orden == 0, descripcion="\n".join(s.titulo for s in relacionados))
        if nuevo:
            cliente.servicios.add(*relacionados)
    for orden, (zona, foto, texto) in enumerate([
        ("Norte de Chile", "norte", "Entornos áridos con alta exposición solar y polvo."),
        ("Centro de Chile", "centro", "Valles, cordillera y entornos urbanos y rurales."),
        ("Sur de Chile", "sur", "Bosques, lluvia y condiciones de alta humedad."),
    ]):
        crear("portada", zona, orden=orden, imagen_inicial=f"pagina_web/{foto}.webp", descripcion=texto,
              resumen=f"Imagen referencial de infraestructura en el {zona.lower()}")
    crear("corporativa", "Quiénes somos", resumen="MILTEL · Grupo GZS",
          descripcion="MILTEL ofrece servicios de ingeniería de telecomunicaciones y construcciones. Sus líneas de trabajo incluyen mantenimiento de sitios, refuerzos estructurales e inventario de infraestructura, además de diseño y construcción de redes de fibra óptica.")
    crear("privacidad", "Política de privacidad", descripcion=(
        "GZ SERVICES AND BUSINESS SPA recibe los datos que compartes al contactar, solicitar una cotización o postular a una vacante. "
        "Se utilizan para revisar tu solicitud, comunicarnos contigo y dar seguimiento. Los antecedentes y documentos que adjuntes se restringen al personal autorizado.\n\n"
        "Puedes enviar consultas sobre tus datos a lsuarez@grupogzs.com. Para postular, comparte solo antecedentes pertinentes para el cargo."
    ))


class Migration(migrations.Migration):
    dependencies = [("pagina_web", "0001_initial")]
    operations = [migrations.RunPython(cargar, migrations.RunPython.noop)]
