import time
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import OperationalError, connection


class Command(BaseCommand):
    help = "Wait until the database accepts connections."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--timeout", type=int, default=60, help="Seconds to wait.")

    def handle(self, *args: Any, **options: Any) -> None:
        deadline = time.monotonic() + options["timeout"]
        while True:
            try:
                connection.ensure_connection()
            except OperationalError:
                if time.monotonic() >= deadline:
                    raise CommandError("Database did not become available in time.") from None
                self.stdout.write("Waiting for database...")
                time.sleep(1)
            else:
                self.stdout.write(self.style.SUCCESS("Database is available."))
                return
