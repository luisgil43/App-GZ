from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("usuarios", "0016_rol_coordinador")]
    operations = [
        migrations.CreateModel(
            name="DispositivoPush",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("token", models.CharField(max_length=150, unique=True)),
                ("sesion", models.CharField(db_index=True, max_length=64)),
                ("plataforma", models.CharField(max_length=7)),
                ("vence", models.DateTimeField()),
                ("usuario", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="AvisoPush",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("tipo", models.CharField(max_length=16)),
                ("referencia", models.PositiveBigIntegerField()),
                ("proximo_intento", models.DateTimeField(db_index=True)),
                ("intentos", models.PositiveSmallIntegerField(default=0)),
                ("ticket", models.CharField(blank=True, max_length=128)),
                ("dispositivo", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="usuarios.dispositivopush")),
            ],
        ),
    ]
