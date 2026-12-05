
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from apps.access_control.models import AccessGrant
from apps.ai_search.models import ResourceChunk
from apps.ai_search.services.retrieval import RetrievalService
from apps.document_processing.models import OCRJob
from apps.identity.models import User
from apps.resources.models import Category, Resource, ResourceFile


class RetrievalSecurityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="retrieval_user",
            password="test-password-123",
        )

        self.resource = Resource.objects.create(
            title="Retrieval Security Test",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.SUBSCRIPTION_LIMITED,
            created_by=self.user,
        )

        self.resource_file = ResourceFile.objects.create(
            resource=self.resource,
            file="resources/retrieval-test.pdf",
            file_type=ResourceFile.FileType.PDF,
            size_bytes=1000,
            sha256="c" * 64,
            is_active=True,
        )

        self.ocr_job = OCRJob.objects.create(
            resource_file=self.resource_file,
            status=OCRJob.Status.COMPLETED,
            extracted_text="Authorized database content.",
            created_by=self.user,
        )

        self.point_id = uuid.uuid4()

        self.chunk = ResourceChunk.objects.create(
            resource_file=self.resource_file,
            ocr_job=self.ocr_job,
            page_number=1,
            chunk_index=0,
            content="Authorized database content.",
            qdrant_point_id=self.point_id,
        )

        self.qdrant_point = SimpleNamespace(
            id=str(self.point_id),
            score=0.95,
            payload={
                "content": "UNAUTHORIZED QDRANT PAYLOAD",
            },
        )

    def grant_read_permission(self):
        return AccessGrant.objects.get_or_create(
            user=self.user,
            resource=self.resource,
            operation=AccessGrant.Operation.READ,
        )

    def search_points(self, points, *, filters=None, limit=5):
        self.grant_read_permission()
        with patch(
            "apps.ai_search.services.retrieval.OllamaEmbeddingService"
        ) as embedding_class, patch(
            "apps.ai_search.services.retrieval.QdrantService"
        ) as qdrant_class:
            embedding_class.return_value.embed.return_value = [0.1] * 1024
            qdrant_class.return_value.search.side_effect = points
            results = RetrievalService().search(
                self.user,
                "test query",
                limit=limit,
                filters=filters or {},
            )
            return results, qdrant_class.return_value.search

    def create_status_candidate(self, status, suffix):
        resource = Resource.objects.create(
            title=f"{status} Retrieval {suffix}",
            status=status,
            access_policy=Resource.AccessPolicy.SUBSCRIPTION_LIMITED,
            created_by=self.user,
        )
        resource_file = ResourceFile.objects.create(
            resource=resource,
            file=f"resources/{status.lower()}-{suffix}.pdf",
            file_type=ResourceFile.FileType.PDF,
            size_bytes=100,
            sha256=uuid.uuid4().hex * 2,
            is_active=True,
        )
        ocr_job = OCRJob.objects.create(
            resource_file=resource_file,
            status=OCRJob.Status.COMPLETED,
            extracted_text=f"{status} indexed content {suffix}",
            created_by=self.user,
        )
        chunk = ResourceChunk.objects.create(
            resource_file=resource_file,
            ocr_job=ocr_job,
            page_number=1,
            chunk_index=0,
            content=f"{status} indexed content {suffix}",
            qdrant_point_id=uuid.uuid4(),
        )
        point = SimpleNamespace(
            id=str(chunk.qdrant_point_id),
            score=0.95,
            payload={},
        )
        return resource, chunk, point

    def retrieve_points_as(self, user, points):
        with patch(
            "apps.ai_search.services.retrieval.OllamaEmbeddingService"
        ) as embedding_class, patch(
            "apps.ai_search.services.retrieval.QdrantService"
        ) as qdrant_class:
            embedding_class.return_value.embed.return_value = [0.1] * 1024
            qdrant_class.return_value.search.return_value = points
            results = RetrievalService().search(
                user,
                "test query",
                limit=5,
            )
        return results

    def create_super_admin(self):
        return User.objects.create_user(
            username="retrieval_super_admin",
            password="test-password-123",
            role=User.Role.ADMIN,
        )

    def test_super_admin_can_retrieve_draft_resource(self):
        resource, chunk, point = self.create_status_candidate(
            Resource.Status.DRAFT,
            "DraftAdmin",
        )

        results = self.retrieve_points_as(self.create_super_admin(), [point])

        self.assertEqual([result.chunk.pk for result in results], [chunk.pk])
        self.assertEqual(
            [result.chunk.resource_file.resource_id for result in results],
            [resource.pk],
        )

    def test_super_admin_can_retrieve_archived_resource(self):
        resource, chunk, point = self.create_status_candidate(
            Resource.Status.ARCHIVED,
            "ArchivedAdmin",
        )

        results = self.retrieve_points_as(self.create_super_admin(), [point])

        self.assertEqual([result.chunk.pk for result in results], [chunk.pk])
        self.assertEqual(
            [result.chunk.resource_file.resource_id for result in results],
            [resource.pk],
        )

    def test_regular_user_cannot_retrieve_draft_resource(self):
        resource, _, point = self.create_status_candidate(
            Resource.Status.DRAFT,
            "DraftUser",
        )

        results = self.retrieve_points_as(self.user, [point])

        self.assertNotIn(
            resource.pk,
            [result.chunk.resource_file.resource_id for result in results],
        )

    def test_regular_user_cannot_retrieve_archived_resource(self):
        resource, _, point = self.create_status_candidate(
            Resource.Status.ARCHIVED,
            "ArchivedUser",
        )

        results = self.retrieve_points_as(self.user, [point])

        self.assertNotIn(
            resource.pk,
            [result.chunk.resource_file.resource_id for result in results],
        )

    @patch("apps.ai_search.services.retrieval.QdrantService")
    @patch("apps.ai_search.services.retrieval.OllamaEmbeddingService")
    def test_user_with_read_permission_receives_chunk(
        self,
        embedding_class,
        qdrant_class,
    ):
        self.grant_read_permission()

        embedding_class.return_value.embed.return_value = [0.1] * 1024
        qdrant_class.return_value.search.return_value = [
            self.qdrant_point
        ]

        service = RetrievalService()
        results = service.search(self.user, "test query")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].chunk, self.chunk)
        self.assertEqual(
            results[0].chunk.content,
            "Authorized database content.",
        )
        self.assertEqual(results[0].score, 0.95)

        self.assertNotEqual(
            results[0].chunk.content,
            "UNAUTHORIZED QDRANT PAYLOAD",
        )

    @patch("apps.ai_search.services.retrieval.QdrantService")
    @patch("apps.ai_search.services.retrieval.OllamaEmbeddingService")
    def test_metadata_permission_does_not_allow_read(
        self,
        embedding_class,
        qdrant_class,
    ):
        AccessGrant.objects.create(
            user=self.user,
            resource=self.resource,
            operation=AccessGrant.Operation.VIEW_METADATA,
        )

        embedding_class.return_value.embed.return_value = [0.1] * 1024
        qdrant_class.return_value.search.return_value = [
            self.qdrant_point
        ]

        service = RetrievalService()
        results = service.search(self.user, "test query")

        self.assertEqual(results, [])

    def test_category_filter(self):
        category = Category.objects.create(name="Science")
        self.resource.category = category
        self.resource.save(update_fields=["category"])

        results, _ = self.search_points(
            [[self.qdrant_point]],
            filters={"category": [category.pk]},
        )
        self.assertEqual([item.chunk.pk for item in results], [self.chunk.pk])

        results, _ = self.search_points(
            [[self.qdrant_point]],
            filters={"category_ids": [category.pk + 1]},
        )
        self.assertEqual(results, [])

    def test_language_filter_is_normalized(self):
        self.resource.language = "EN"
        self.resource.save(update_fields=["language"])

        results, _ = self.search_points(
            [[self.qdrant_point]],
            filters={"languages": ["en"]},
        )
        self.assertEqual(len(results), 1)

        results, _ = self.search_points(
            [[self.qdrant_point]],
            filters={"languages": ["fa"]},
        )
        self.assertEqual(results, [])

    def test_file_type_filter_uses_active_resource_file(self):
        results, _ = self.search_points(
            [[self.qdrant_point]],
            filters={"file_types": ["PDF"]},
        )
        self.assertEqual(len(results), 1)

        results, _ = self.search_points(
            [[self.qdrant_point]],
            filters={"file_types": ["EPUB"]},
        )
        self.assertEqual(results, [])

    def test_year_and_calendar_filters(self):
        self.resource.publication_year = 1402
        self.resource.publication_year_calendar = "JALALI"
        self.resource.save(update_fields=[
            "publication_year", "publication_year_calendar"
        ])

        results, _ = self.search_points(
            [[self.qdrant_point]],
            filters={
                "year_from": 1400,
                "year_to": 1405,
                "year_calendar": "JALALI",
            },
        )
        self.assertEqual(len(results), 1)

        results, _ = self.search_points(
            [[self.qdrant_point]],
            filters={"year": 1402, "year_calendar": "GREGORIAN"},
        )
        self.assertEqual(results, [])

    def test_title_sort_overrides_qdrant_order(self):
        other_resource = Resource.objects.create(
            title="A First Title",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.SUBSCRIPTION_LIMITED,
            created_by=self.user,
        )
        other_file = ResourceFile.objects.create(
            resource=other_resource,
            file="resources/first-title.pdf",
            file_type=ResourceFile.FileType.PDF,
            size_bytes=100,
            sha256="e" * 64,
            is_active=True,
        )
        other_job = OCRJob.objects.create(
            resource_file=other_file,
            status=OCRJob.Status.COMPLETED,
            extracted_text="First title content",
            created_by=self.user,
        )
        other_chunk = ResourceChunk.objects.create(
            resource_file=other_file,
            ocr_job=other_job,
            page_number=1,
            chunk_index=0,
            content="First title content",
            qdrant_point_id=uuid.uuid4(),
        )
        AccessGrant.objects.create(
            user=self.user,
            resource=other_resource,
            operation=AccessGrant.Operation.READ,
        )
        other_point = SimpleNamespace(
            id=str(other_chunk.qdrant_point_id), score=0.99, payload={}
        )

        results, _ = self.search_points(
            [[self.qdrant_point, other_point]],
            filters={"sort": "title"},
            limit=2,
        )
        self.assertEqual(
            [item.chunk.resource_file.resource.title for item in results],
            ["A First Title", self.resource.title],
        )

        results, _ = self.search_points(
            [[self.qdrant_point, other_point]],
            filters={"sort": "publication_year"},
            limit=2,
        )
        self.assertEqual(
            [item.chunk.resource_file.resource_id for item in results],
            [self.resource.pk, other_resource.pk],
        )

        results, _ = self.search_points(
            [[self.qdrant_point, other_point]],
            filters={"sort": "created_at"},
            limit=2,
        )
        self.assertEqual(
            [item.chunk.resource_file.resource_id for item in results],
            [other_resource.pk, self.resource.pk],
        )

        results, _ = self.search_points(
            [[self.qdrant_point, other_point]],
            filters={},
            limit=2,
        )
        self.assertEqual(
            [item.chunk.pk for item in results],
            [self.chunk.pk, other_chunk.pk],
        )

    def test_relevance_fetches_more_candidates_until_limit_is_met(self):
        self.grant_read_permission()
        unrelated_points = [
            SimpleNamespace(id=str(uuid.uuid4()), score=1.0, payload={})
            for _ in range(20)
        ]
        second_batch = [self.qdrant_point]
        with patch(
            "apps.ai_search.services.retrieval.OllamaEmbeddingService"
        ) as embedding_class, patch(
            "apps.ai_search.services.retrieval.QdrantService"
        ) as qdrant_class:
            embedding_class.return_value.embed.return_value = [0.1] * 1024
            qdrant_class.return_value.search.side_effect = [
                unrelated_points,
                second_batch,
            ]

            results = RetrievalService().search(
                self.user, "test query", limit=1
            )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].chunk.pk, self.chunk.pk)
        self.assertEqual(qdrant_class.return_value.search.call_count, 2)
        self.assertEqual(
            [call.kwargs["offset"] for call in qdrant_class.return_value.search.call_args_list],
            [0, 20],
        )

    def test_duplicate_candidate_does_not_satisfy_limit_early(self):
        self.grant_read_permission()

        other_resource = Resource.objects.create(
            title="Next authorized resource",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.SUBSCRIPTION_LIMITED,
            created_by=self.user,
        )
        other_file = ResourceFile.objects.create(
            resource=other_resource,
            file="resources/next-authorized.pdf",
            file_type=ResourceFile.FileType.PDF,
            size_bytes=100,
            sha256="f" * 64,
            is_active=True,
        )
        other_job = OCRJob.objects.create(
            resource_file=other_file,
            status=OCRJob.Status.COMPLETED,
            extracted_text="Next authorized content",
            created_by=self.user,
        )
        other_chunk = ResourceChunk.objects.create(
            resource_file=other_file,
            ocr_job=other_job,
            page_number=1,
            chunk_index=0,
            content="Next authorized content",
            qdrant_point_id=uuid.uuid4(),
        )
        AccessGrant.objects.create(
            user=self.user,
            resource=other_resource,
            operation=AccessGrant.Operation.READ,
        )
        other_point = SimpleNamespace(
            id=str(other_chunk.qdrant_point_id),
            score=0.90,
            payload={},
        )

        first_batch = [self.qdrant_point] + [
            SimpleNamespace(id=str(uuid.uuid4()), score=0.8, payload={})
            for _ in range(19)
        ]
        repeated_point = SimpleNamespace(
            id=str(self.point_id), score=0.10, payload={}
        )
        second_batch = [repeated_point] + [
            SimpleNamespace(id=str(uuid.uuid4()), score=0.7, payload={})
            for _ in range(19)
        ]

        with patch(
            "apps.ai_search.services.retrieval.OllamaEmbeddingService"
        ) as embedding_class, patch(
            "apps.ai_search.services.retrieval.QdrantService"
        ) as qdrant_class:
            embedding_class.return_value.embed.return_value = [0.1] * 1024
            qdrant_class.return_value.search.side_effect = [
                first_batch,
                second_batch,
                [other_point],
            ]

            results = RetrievalService().search(
                self.user,
                "test query",
                limit=2,
            )

        self.assertEqual(
            [result.chunk.pk for result in results],
            [self.chunk.pk, other_chunk.pk],
        )
        self.assertEqual([result.score for result in results], [0.95, 0.90])
        self.assertEqual(qdrant_class.return_value.search.call_count, 3)
        self.assertEqual(
            [
                call.kwargs["offset"]
                for call in qdrant_class.return_value.search.call_args_list
            ],
            [0, 20, 40],
        )

    @patch("apps.ai_search.services.retrieval.QdrantService")
    @patch("apps.ai_search.services.retrieval.OllamaEmbeddingService")
    def test_inactive_resource_file_is_not_retrieved(
        self,
        embedding_class,
        qdrant_class,
    ):
        self.grant_read_permission()

        self.resource_file.is_active = False
        self.resource_file.save()

        embedding_class.return_value.embed.return_value = [0.1] * 1024
        qdrant_class.return_value.search.return_value = [
            self.qdrant_point
        ]

        service = RetrievalService()
        results = service.search(self.user, "test query")

        self.assertEqual(results, [])

    @patch("apps.ai_search.services.retrieval.QdrantService")
    @patch("apps.ai_search.services.retrieval.OllamaEmbeddingService")
    def test_inactive_user_cannot_search(
        self,
        embedding_class,
        qdrant_class,
    ):
        self.user.is_active = False
        self.user.save()

        service = RetrievalService()
        results = service.search(self.user, "test query")

        self.assertEqual(results, [])
        embedding_class.assert_not_called()
        qdrant_class.assert_not_called()

    @patch("apps.ai_search.services.retrieval.QdrantService")
    @patch("apps.ai_search.services.retrieval.OllamaEmbeddingService")
    def test_anonymous_user_cannot_search(
        self,
        embedding_class,
        qdrant_class,
    ):
        from django.contrib.auth.models import AnonymousUser

        service = RetrievalService()
        results = service.search(AnonymousUser(), "test query")

        self.assertEqual(results, [])
        embedding_class.assert_not_called()
        qdrant_class.assert_not_called()

    def test_empty_query_is_rejected(self):
        service = RetrievalService()

        with self.assertRaises(ValueError):
            service.search(self.user, "   ")

    def test_invalid_limit_is_rejected(self):
        service = RetrievalService()

        with self.assertRaises(ValueError):
            service.search(self.user, "test query", limit=0)

        with self.assertRaises(ValueError):
            service.search(self.user, "test query", limit=21)
