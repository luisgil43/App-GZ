from django.db import migrations


def crear_app(apps, schema_editor):
    contenido = apps.get_model("pagina_web", "Contenido")
    contenido.objects.using(schema_editor.connection.alias).get_or_create(
        tipo="aplicaciones", slug="miltel", defaults={
            "titulo": "Miltel",
            "estado": "publicado",
            "resumen": "Coordina trabajos en terreno y reúne asignaciones, requerimientos y evidencias en una misma app móvil.",
            "seo_descripcion": "Conoce Miltel, la app de gestión en terreno para asignaciones, requerimientos y evidencias con ubicación.",
            "destacado": True,
        },
    )


class Migration(migrations.Migration):
    dependencies = [("pagina_web", "0005_alter_contenido_tipo")]
    operations = [migrations.RunPython(crear_app, migrations.RunPython.noop)]
