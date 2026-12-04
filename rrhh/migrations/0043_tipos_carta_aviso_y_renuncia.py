from django.db import migrations


def configurar_tipos(apps, schema_editor):
    Tipo = apps.get_model("rrhh", "TipoDocumentoLaboral")
    tipos = Tipo.objects.using(schema_editor.connection.alias)
    for nombre, opciones, cierra in (
        ("Carta de aviso", ["Carta de aviso", "Carta aviso", "Carta de aviso firmada"], False),
        ("Renuncia", ["Renuncia", "Carta de renuncia"], True),
    ):
        valores = dict(afecta_vigencia=False, cierra_relacion_laboral=cierra,
                       genera_alerta_vencimiento=False, activo=True)
        existentes = tipos.none()
        for opcion in opciones:
            existentes |= tipos.filter(nombre__iexact=opcion)
        if not existentes.update(**valores):
            tipos.create(nombre=nombre, **valores)


class Migration(migrations.Migration):
    dependencies = [("rrhh", "0042_registrohuellalaboral")]
    operations = [migrations.RunPython(configurar_tipos, migrations.RunPython.noop)]
