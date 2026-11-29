from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.identity.models import User
from apps.resources.models import (
    Author,
    Category,
    Collection,
    Resource,
    ResourceActivity,
    Tag,
)
from apps.subscriptions.models import SubscriptionPlan, UserSubscription
from apps.access_control.models import AuditLog


PREFIX = "PHASE6_TEST_"


class Command(BaseCommand):
    help = "Create realistic, repeatable Phase 6 dashboard test data."

    def handle(self, *args, **options):
        now = timezone.now()

        users = []
        user_specs = [
            ("admin", User.Role.ADMIN, True, True),
            ("librarian", User.Role.LIBRARIAN, True, False),
            ("user_01", User.Role.USER, True, False),
            ("user_02", User.Role.USER, True, False),
            ("inactive_user", User.Role.USER, False, False),
        ]

        for suffix, role, active, staff in user_specs:
            username = PREFIX.lower() + suffix
            user, created = User.objects.get_or_create(
                username=username,
                defaults={
                    "role": role,
                    "is_active": active,
                    "is_staff": staff,
                    "is_superuser": suffix == "admin",
                    "display_name": PREFIX + suffix,
                    "email": username + "@example.test",
                },
            )
            if created:
                user.set_password("Phase6-Test-Only-2026!")
                user.save(update_fields=["password"])
            users.append(user)

        admin_user = users[0]
        regular_users = users[2:4]

        categories = []
        for index in range(1, 6):
            category, _ = Category.objects.get_or_create(
                name=f"{PREFIX}Category_{index:02d}"
            )
            categories.append(category)

        authors = []
        for index in range(1, 11):
            author, _ = Author.objects.get_or_create(
                name=f"{PREFIX}Author_{index:02d}"
            )
            authors.append(author)

        tags = []
        for index in range(1, 11):
            tag, _ = Tag.objects.get_or_create(
                name=f"{PREFIX}Tag_{index:02d}"
            )
            tags.append(tag)

        statuses = [
            Resource.Status.PUBLISHED,
            Resource.Status.DRAFT,
            Resource.Status.ARCHIVED,
        ]
        policies = [
            Resource.AccessPolicy.PUBLIC,
            Resource.AccessPolicy.REGISTERED_ONLY,
            Resource.AccessPolicy.SUBSCRIPTION_LIMITED,
            Resource.AccessPolicy.GROUP_SPECIFIC,
            Resource.AccessPolicy.CONFIDENTIAL,
        ]

        resources = []
        for index in range(1, 101):
            title = f"{PREFIX}Resource_{index:04d}"
            resource, _ = Resource.objects.get_or_create(
                title=title,
                defaults={
                    "publisher": f"{PREFIX}Publisher_{index % 10:02d}",
                    "publication_year": 2015 + index % 12,
                    "publication_year_calendar": "GREGORIAN",
                    "language": "English" if index % 2 else "Persian",
                    "category": categories[(index - 1) % len(categories)],
                    "keywords": f"{PREFIX}keyword_{index % 20:02d}",
                    "description": (
                        "Synthetic test resource for Phase 6 dashboard "
                        "and reporting performance measurements."
                    ),
                    "status": statuses[(index - 1) % len(statuses)],
                    "access_policy": policies[(index - 1) % len(policies)],
                    "created_by": admin_user,
                },
            )
            resource.authors.add(authors[(index - 1) % len(authors)])
            resource.tags.add(tags[(index - 1) % len(tags)])
            resources.append(resource)

        collections = []
        for index in range(1, 6):
            collection, _ = Collection.objects.get_or_create(
                name=f"{PREFIX}Collection_{index:02d}",
                defaults={
                    "description": (
                        f"Synthetic collection {index} for Phase 6 tests."
                    ),
                    "access_policy": policies[(index - 1) % len(policies)],
                    "created_by": admin_user,
                    "is_active": index != 5,
                },
            )
            collection.resources.add(*resources[(index - 1) * 20:index * 20])
            collections.append(collection)

        plan, _ = SubscriptionPlan.objects.get_or_create(
            name=PREFIX + "Monthly_Plan",
            defaults={
                "description": "Synthetic plan for Phase 6 testing.",
                "duration_days": 30,
                "price": 100000,
                "is_active": True,
            },
        )

        for index, user in enumerate(regular_users):
            if not UserSubscription.objects.filter(
                user=user,
                plan=plan,
            ).exists():
                UserSubscription.objects.create(
                    user=user,
                    plan=plan,
                    start_date=now - timedelta(days=5 + index),
                    end_date=now + timedelta(days=25 - index),
                    status=UserSubscription.Status.ACTIVE,
                )

        existing_activities = ResourceActivity.objects.filter(
            resource_title__startswith=PREFIX
        ).count()

        activity_target = 10000
        activity_remaining = max(0, activity_target - existing_activities)

        activity_rows = []
        event_types = [
            ResourceActivity.EventType.VIEW,
            ResourceActivity.EventType.DOWNLOAD,
        ]

        for index in range(activity_remaining):
            resource = resources[index % len(resources)]
            activity_rows.append(
                ResourceActivity(
                    resource=resource,
                    resource_title=resource.title,
                    event_type=event_types[index % 2],
                    user=regular_users[index % len(regular_users)],
                )
            )

        if activity_rows:
            ResourceActivity.objects.bulk_create(
                activity_rows,
                batch_size=1000,
            )

        existing_audits = AuditLog.objects.filter(
            target_label__startswith=PREFIX
        ).count()

        audit_target = 3000
        audit_remaining = max(0, audit_target - existing_audits)

        actions = [
            "RESOURCE_CREATED",
            "RESOURCE_STATUS_CHANGED",
            "RESOURCE_ACCESS_POLICY_CHANGED",
            "COLLECTION_CREATED",
            "COLLECTION_ACCESS_POLICY_CHANGED",
            "SUBSCRIPTION_ACTIVATED",
            "SUBSCRIPTION_CANCELLED",
            "ROLE_CHANGED",
            "ACCOUNT_STATUS_CHANGED",
        ]

        audit_rows = []
        for index in range(audit_remaining):
            resource = resources[index % len(resources)]
            audit_rows.append(
                AuditLog(
                    actor=users[index % len(users)],
                    action=actions[index % len(actions)],
                    target_type=(
                        "Resource" if index % 2 == 0 else "Subscription"
                    ),
                    target_id=str(resource.pk),
                    target_label=resource.title,
                    result=(
                        AuditLog.Result.SUCCESS
                        if index % 10 != 0
                        else AuditLog.Result.FAILURE
                    ),
                    source=(
                        AuditLog.Source.ADMIN
                        if index % 2 == 0
                        else AuditLog.Source.API
                    ),
                    details={},
                )
            )

        if audit_rows:
            AuditLog.objects.bulk_create(
                audit_rows,
                batch_size=1000,
            )

        self.stdout.write(self.style.SUCCESS(
            "Phase 6 test data is ready."
        ))
        self.stdout.write(f"Users: {User.objects.filter(username__startswith=PREFIX.lower()).count()}")
        self.stdout.write(f"Categories: {Category.objects.filter(name__startswith=PREFIX).count()}")
        self.stdout.write(f"Authors: {Author.objects.filter(name__startswith=PREFIX).count()}")
        self.stdout.write(f"Tags: {Tag.objects.filter(name__startswith=PREFIX).count()}")
        self.stdout.write(f"Resources: {Resource.objects.filter(title__startswith=PREFIX).count()}")
        self.stdout.write(f"Collections: {Collection.objects.filter(name__startswith=PREFIX).count()}")
        self.stdout.write(f"Subscriptions: {UserSubscription.objects.filter(plan=plan).count()}")
        self.stdout.write(f"Resource activities: {ResourceActivity.objects.filter(resource_title__startswith=PREFIX).count()}")
        self.stdout.write(f"Audit logs: {AuditLog.objects.filter(target_label__startswith=PREFIX).count()}")
