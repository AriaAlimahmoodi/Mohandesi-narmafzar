import math
import statistics
import time

from django.core.management.base import BaseCommand, CommandError
from rest_framework.test import APIClient

from apps.identity.models import User


class Command(BaseCommand):
    help = "Benchmark Phase 6 dashboard and audit API endpoints."

    def add_arguments(self, parser):
        parser.add_argument("--iterations", type=int, default=50)
        parser.add_argument("--warmup", type=int, default=5)

    def handle(self, *args, **options):
        iterations = options["iterations"]
        warmup = options["warmup"]

        if iterations < 1:
            raise CommandError("--iterations must be at least 1.")

        if warmup < 0:
            raise CommandError("--warmup cannot be negative.")

        username = "phase6_test_admin"

        try:
            admin = User.objects.get(username=username)
        except User.DoesNotExist:
            raise CommandError(
                f"Test admin '{username}' was not found. "
                "Run seed_phase6_testdata first."
            )

        if not admin.is_active:
            raise CommandError("The test admin account is inactive.")

        client = APIClient(HTTP_HOST='localhost')
        client.force_authenticate(user=admin)

        endpoints = [
            (
                "Dashboard overview",
                "/api/v1/dashboard/overview/",
            ),
            (
                "Resource activity report",
                "/api/v1/dashboard/resource-activity/",
            ),
            (
                "Audit log list",
                "/api/v1/access-control/audit-logs/",
            ),
            (
                "Filtered audit logs",
                "/api/v1/access-control/audit-logs/"
                "?action=RESOURCE_CREATED&target_type=Resource",
            ),
        ]

        self.stdout.write(
            self.style.NOTICE(
                f"Phase 6 API benchmark: {iterations} iterations, "
                f"{warmup} warmup requests per endpoint."
            )
        )
        self.stdout.write(f"Database user: {username}")
        self.stdout.write("")

        for label, url in endpoints:
            for _ in range(warmup):
                client.get(url)

            durations = []
            status_counts = {}

            for _ in range(iterations):
                started = time.perf_counter()
                response = client.get(url)
                elapsed_ms = (time.perf_counter() - started) * 1000

                durations.append(elapsed_ms)
                status_counts[response.status_code] = (
                    status_counts.get(response.status_code, 0) + 1
                )

            ordered = sorted(durations)
            p95_index = max(0, math.ceil(0.95 * len(ordered)) - 1)

            average = statistics.mean(durations)
            median = statistics.median(durations)
            p95 = ordered[p95_index]
            maximum = max(durations)

            self.stdout.write(self.style.HTTP_INFO(label))
            self.stdout.write(f"  Endpoint: {url}")
            self.stdout.write(f"  Requests: {iterations}")
            self.stdout.write(f"  HTTP statuses: {status_counts}")
            self.stdout.write(f"  Average: {average:.2f} ms")
            self.stdout.write(f"  Median:  {median:.2f} ms")
            self.stdout.write(f"  P95:     {p95:.2f} ms")
            self.stdout.write(f"  Max:     {maximum:.2f} ms")
            self.stdout.write("")

        self.stdout.write(
            self.style.SUCCESS("Benchmark completed.")
        )
