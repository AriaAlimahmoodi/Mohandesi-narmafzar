from django.core.management.base import BaseCommand

from apps.subscriptions.services import expire_due_subscriptions


class Command(BaseCommand):
    help = "Mark active subscriptions whose end date has passed as expired."

    def handle(self, *args, **options):
        count = expire_due_subscriptions()
        self.stdout.write(
            self.style.SUCCESS(f"Expired {count} subscription(s).")
        )
