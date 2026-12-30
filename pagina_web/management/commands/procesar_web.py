from datetime import timedelta
from urllib.parse import urlsplit

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from pagina_web.correos import enviar_aviso
from pagina_web.models import Notificacion, Visita


class Command(BaseCommand):
    help = "Envía avisos pendientes de la web y depura analítica de más de 365 días."

    def add_arguments(self, parser):
        parser.add_argument("--origen", required=True)
        parser.add_argument("--limite", type=int, default=30)

    def handle(self, *args, **options):
        origen = urlsplit(options["origen"])
        if origen.scheme not in {"http", "https"} or not origen.hostname or origen.username or origen.path not in {"", "/"} or origen.query or origen.fragment:
            raise CommandError("Indica un origen completo sin ruta, credenciales ni parámetros.")
        base = f"{origen.scheme}://{origen.netloc}"
        limite = max(1, min(100, options["limite"]))
        avisos = list(Notificacion.objects.filter(estado="Pendiente").select_related("solicitud").order_by("pk")[:limite])
        for aviso in avisos:
            enviar_aviso(aviso, base)
        Visita.objects.filter(dia__lt=timezone.localdate() - timedelta(days=365)).delete()
        self.stdout.write(f"Avisos procesados: {len(avisos)}.")
