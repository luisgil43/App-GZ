from time import sleep

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from usuarios.push import publicar_pendientes


class Command(BaseCommand):
    help = "Entrega los avisos móviles pendientes y revisa los recibos de Expo."

    def add_arguments(self, parser):
        parser.add_argument("--continuo", action="store_true", help="Procesa la cola cada 15 segundos.")

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            publicar_pendientes()
            if not options["continuo"]:
                return
            sleep(15)
