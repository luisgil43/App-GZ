from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("operaciones", "0037_tarifaactividadtecnico_utilizada"),
    ]

    operations = [
        migrations.AddField(
            model_name="monthlypayment",
            name="detalle_tecnico_aprobado",
            field=models.JSONField(null=True, blank=True, editable=False),
        ),
    ]
