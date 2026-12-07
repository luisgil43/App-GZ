from django.db import migrations


def registrar_rol(apps, schema_editor):
    apps.get_model("usuarios", "Rol").objects.using(schema_editor.connection.alias).get_or_create(nombre="coordinador")


class Migration(migrations.Migration):
    dependencies = [("usuarios", "0015_vincular_firma_representante")]
    operations = [migrations.RunPython(registrar_rol, migrations.RunPython.noop)]
