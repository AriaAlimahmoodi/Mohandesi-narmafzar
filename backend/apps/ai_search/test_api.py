import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from apps.ai_search.models import (
    AISearchCitation,
    AISearchQuery,
    ResourceChunk,
)
from apps.access_control.models import AccessGrant
from apps.document_processing.models import OCRJob
from apps.identity.models import User
from apps.resources.models import Resource, ResourceFile


class AISearchAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()

        parser_patcher = patch("apps.ai_search.views.OllamaIntentParser")
        self.parser_class = parser_patcher.start()
        self.addCleanup(parser_patcher.stop)

        self.parser_class.return_value.parse.return_value = {
            "query": "database",
            "filters": {},
        }

        self.user = User.objects.create_user(
            username="ai_search_user",
            password="test-password-123",
        )

        self.resource = Resource.objects.create(
            title="AI Search Test Resource",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.PUBLIC,
            created_by=self.user,
        )

        self.resource_file = ResourceFile.objects.create(
            resource=self.resource,
            file="resources/ai-search-test.pdf",
            file_type=ResourceFile.FileType.PDF,
            size_bytes=1000,
            sha256="d" * 64,
            is_active=True,
        )

        self.ocr_job = OCRJob.objects.create(
            resource_file=self.resource_file,
            status=OCRJob.Status.COMPLETED,
            extracted_text="Test content for AI search.",
            created_by=self.user,
        )

        self.chunk = ResourceChunk.objects.create(
            resource_file=self.resource_file,
            ocr_job=self.ocr_job,
            page_number=3,
            chunk_index=0,
            content="This is an example of retrieved content.",
        )

        self.retrieved_result = SimpleNamespace(
            chunk=self.chunk,
            score=0.95,
        )

        self.url = "/api/v1/ai-search/"

    def post_fallback_results(self, results):
        self.authenticate()
        self.parser_class.return_value.parse.return_value = {
            "query": "database",
            "filters": {},
        }
        with patch("apps.ai_search.views.RetrievalService") as retrieval_class:
            retrieval_class.return_value.search.side_effect = RuntimeError(
                "Retrieval service unavailable"
            )
            with patch(
                "apps.ai_search.views.search_resources",
                return_value={"results": results},
            ):
                return self.client.post(
                    self.url,
                    {"query": "database"},
                    format="json",
                )

    def authenticate(self):
        self.client.force_authenticate(user=self.user)

    def test_anonymous_user_cannot_search(self):
        response = self.client.post(
            self.url,
            {"query": "database"},
            format="json",
        )

        self.assertIn(
            response.status_code,
            [
                status.HTTP_401_UNAUTHORIZED,
                status.HTTP_403_FORBIDDEN,
            ],
        )

        self.assertEqual(AISearchQuery.objects.count(), 0)

    def test_empty_query_is_rejected(self):
        self.authenticate()

        response = self.client.post(
            self.url,
            {"query": "   "},
            format="json",
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        self.assertEqual(AISearchQuery.objects.count(), 0)

    def test_invalid_limit_is_rejected(self):
        self.authenticate()

        response = self.client.post(
            self.url,
            {
                "query": "database",
                "limit": 25,
            },
            format="json",
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        self.assertEqual(AISearchQuery.objects.count(), 0)

    @patch("apps.ai_search.views.RetrievalService")
    def test_successful_search_saves_query_and_citation(
        self,
        retrieval_class,
    ):
        self.authenticate()

        retrieval_class.return_value.search.return_value = [
            self.retrieved_result
        ]

        response = self.client.post(
            self.url,
            {
                "query": "database",
                "limit": 5,
            },
            format="json",
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_200_OK,
        )

        self.assertEqual(response.data["query"], "database")
        self.assertEqual(response.data["results_count"], 1)
        self.assertEqual(len(response.data["citations"]), 1)

        citation = response.data["citations"][0]

        self.assertEqual(
            citation["resource_id"],
            self.resource.id,
        )
        self.assertEqual(
            citation["resource_title"],
            self.resource.title,
        )
        self.assertEqual(citation["page_number"], 3)
        self.assertEqual(citation["chunk_id"], self.chunk.id)
        self.assertEqual(citation["relevance_score"], 0.95)

        search_query = AISearchQuery.objects.get(
            id=response.data["search_id"]
        )

        self.assertEqual(search_query.user, self.user)
        self.assertEqual(search_query.query, "database")
        self.assertEqual(search_query.status, "COMPLETED")

        self.assertEqual(AISearchCitation.objects.count(), 1)

        saved_citation = AISearchCitation.objects.get(
            search_query=search_query
        )

        self.assertEqual(saved_citation.resource, self.resource)
        self.assertEqual(saved_citation.resource_file, self.resource_file)
        self.assertEqual(saved_citation.chunk, self.chunk)
        self.assertEqual(saved_citation.page_number, 3)

        retrieval_class.return_value.search.assert_called_once_with(
            user=self.user,
            query="database",
            limit=5,
            filters={},
        )

    @patch("apps.ai_search.views.RetrievalService")
    def test_search_without_results_returns_empty_citations(
        self,
        retrieval_class,
    ):
        self.authenticate()

        retrieval_class.return_value.search.return_value = []

        response = self.client.post(
            self.url,
            {"query": "unknown topic"},
            format="json",
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_200_OK,
        )

        self.assertEqual(response.data["results_count"], 0)
        self.assertEqual(response.data["citations"], [])
        self.assertEqual(response.data["search_mode"], "AGENT")
        self.assertFalse(response.data["fallback_used"])
        self.assertIsNone(response.data["notice"])
        self.assertIn("sufficient evidence", response.data["answer"])

        self.assertEqual(AISearchQuery.objects.count(), 1)
        self.assertEqual(AISearchCitation.objects.count(), 0)

    @patch("apps.ai_search.views.RetrievalService")
    def test_parsed_filters_are_forwarded_to_vector_retrieval(
        self,
        retrieval_class,
    ):
        self.authenticate()
        filters = {
            "category": [3],
            "language": ["fa"],
            "file_type": ["PDF"],
            "year": 1403,
            "year_calendar": "JALALI",
            "sort": "publication_year",
        }
        self.parser_class.return_value.parse.return_value = {
            "query": "library science",
            "filters": filters,
        }
        retrieval_class.return_value.search.return_value = []

        response = self.client.post(
            self.url,
            {"query": "کتابخانه", "think": True},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["think"])
        retrieval_class.return_value.search.assert_called_once_with(
            user=self.user,
            query="library science",
            limit=5,
            filters=filters,
        )

    @patch("apps.ai_search.services.retrieval.QdrantService")
    @patch("apps.ai_search.services.retrieval.OllamaEmbeddingService")
    def test_unreadable_chunk_is_not_in_answer_or_citations(
        self,
        embedding_class,
        qdrant_class,
    ):
        self.authenticate()
        self.chunk.qdrant_point_id = uuid.uuid4()
        self.chunk.save(update_fields=["qdrant_point_id"])
        embedding_class.return_value.embed.return_value = [0.1] * 1024
        qdrant_class.return_value.search.return_value = [
            SimpleNamespace(
                id=str(self.chunk.qdrant_point_id),
                score=0.99,
                payload={"content": self.chunk.content},
            )
        ]

        response = self.client.post(
            self.url,
            {"query": "database"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["citations"], [])
        self.assertNotIn(self.chunk.content, response.data["answer"])
        self.assertEqual(AISearchCitation.objects.count(), 0)

    @patch("apps.ai_search.views.search_resources")
    @patch("apps.ai_search.views.RetrievalService")
    def test_retrieval_failure_uses_advanced_fallback(
        self,
        retrieval_class,
        search_resources_mock,
    ):
        self.authenticate()

        self.parser_class.return_value.parse.return_value = {
            "query": "database",
            "filters": {
                "category": [11],
                "language": ["en"],
                "file_type": ["PDF"],
                "year_from": 2000,
                "year_to": 2020,
                "year_calendar": "GREGORIAN",
                "sort": "title",
            },
        }

        retrieval_class.return_value.search.side_effect = RuntimeError(
            "Retrieval service unavailable"
        )

        search_resources_mock.return_value = {
            "query": "database",
            "count": 1,
            "page": 1,
            "page_size": 5,
            "total_pages": 1,
            "results": [
                {
                    "id": self.resource.id,
                    "title": self.resource.title,
                    "snippet": "Database resource excerpt.",
                }
            ],
            "suggestions": [],
            "spelling_suggestions": [],
        }

        response = self.client.post(
            self.url,
            {
                "query": "database",
                "limit": 5,
                "think": True,
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["fallback_used"])
        self.assertEqual(
            response.data["search_mode"],
            "ADVANCED_FALLBACK",
        )
        self.assertTrue(response.data["think"])
        self.assertIsNotNone(response.data["notice"])
        self.assertEqual(response.data["results_count"], 1)
        self.assertEqual(len(response.data["citations"]), 1)

        citation = response.data["citations"][0]
        self.assertEqual(citation["resource_id"], self.resource.id)
        self.assertEqual(citation["resource_title"], self.resource.title)
        self.assertIsNone(citation["page_number"])
        self.assertIsNone(citation["chunk_id"])
        self.assertEqual(
            citation["excerpt"],
            "Database resource excerpt.",
        )

        saved_query = AISearchQuery.objects.get(
            id=response.data["search_id"]
        )
        self.assertEqual(saved_query.search_mode, "ADVANCED_FALLBACK")
        self.assertEqual(AISearchCitation.objects.count(), 1)
        saved_citation = AISearchCitation.objects.get()
        self.assertIsNone(saved_citation.resource_file)
        self.assertIsNone(response.data["citations"][0]["resource_file_id"])

        search_resources_mock.assert_called_once()
        fallback_params = search_resources_mock.call_args.kwargs["params"]
        self.assertEqual(fallback_params.getlist("category"), ["11"])
        self.assertEqual(fallback_params.getlist("language"), ["en"])
        self.assertEqual(fallback_params.getlist("file_type"), ["PDF"])
        self.assertEqual(fallback_params.get("year_from"), "2000")
        self.assertEqual(fallback_params.get("year_to"), "2020")
        self.assertEqual(fallback_params.get("year_calendar"), "GREGORIAN")
        self.assertEqual(fallback_params.get("sort"), "title")

    def test_fallback_citation_uses_file_of_matching_ocr_job(self):
        self.resource.access_policy = Resource.AccessPolicy.PUBLIC
        self.resource.save(update_fields=["access_policy"])
        AccessGrant.objects.create(
            user=self.user,
            resource=self.resource,
            operation=AccessGrant.Operation.READ,
        )
        self.resource_file.is_active = False
        self.resource_file.save(update_fields=["is_active"])
        matching_file = ResourceFile.objects.create(
            resource=self.resource,
            file="resources/ai-search-matching-file.pdf",
            file_type=ResourceFile.FileType.PDF,
            size_bytes=500,
            sha256="e" * 64,
            version=2,
            is_active=True,
        )
        OCRJob.objects.create(
            resource_file=matching_file,
            status=OCRJob.Status.COMPLETED,
            extracted_text="Distinctive database phrase in second file.",
            created_by=self.user,
        )
        self.parser_class.return_value.parse.return_value = {
            "query": "distinctive database phrase",
            "filters": {},
        }
        self.authenticate()

        with patch("apps.ai_search.views.RetrievalService") as retrieval_class:
            retrieval_class.return_value.search.side_effect = RuntimeError(
                "Retrieval service unavailable"
            )
            response = self.client.post(
                self.url,
                {"query": "distinctive database phrase"},
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        citation = AISearchCitation.objects.get()
        self.assertEqual(citation.resource, self.resource)
        self.assertEqual(citation.resource_file, matching_file)
        self.assertEqual(
            response.data["citations"][0]["resource_file_id"],
            matching_file.pk,
        )
        self.assertIn("Distinctive", citation.excerpt)

    def test_fallback_citation_rejects_file_from_another_resource(self):
        foreign_resource = Resource.objects.create(
            title="Another visible resource",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.PUBLIC,
            created_by=self.user,
        )
        foreign_file = ResourceFile.objects.create(
            resource=foreign_resource,
            file="resources/foreign-fallback.pdf",
            file_type=ResourceFile.FileType.PDF,
            size_bytes=100,
            sha256="f" * 64,
            is_active=True,
        )

        response = self.post_fallback_results([{
            "id": self.resource.pk,
            "title": self.resource.title,
            "snippet": "Fallback excerpt.",
            "resource_file_id": foreign_file.pk,
        }])

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        citation = AISearchCitation.objects.get()
        self.assertEqual(citation.resource, self.resource)
        self.assertIsNone(citation.resource_file)
        self.assertIsNone(response.data["citations"][0]["resource_file_id"])

    def test_fallback_citation_rejects_inactive_file(self):
        inactive_file = ResourceFile.objects.create(
            resource=self.resource,
            file="resources/inactive-fallback.pdf",
            file_type=ResourceFile.FileType.PDF,
            size_bytes=100,
            sha256="a" * 64,
            version=2,
            is_active=False,
        )

        response = self.post_fallback_results([{
            "id": self.resource.pk,
            "title": self.resource.title,
            "snippet": "Fallback excerpt.",
            "resource_file_id": inactive_file.pk,
        }])

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        citation = AISearchCitation.objects.get()
        self.assertEqual(citation.resource, self.resource)
        self.assertIsNone(citation.resource_file)
        self.assertIsNone(response.data["citations"][0]["resource_file_id"])

    def test_fallback_citation_skips_resource_outside_users_visible_results(self):
        private_resource = Resource.objects.create(
            title="Private fallback resource",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.SUBSCRIPTION_LIMITED,
            created_by=self.user,
        )

        response = self.post_fallback_results([{
            "id": private_resource.pk,
            "title": private_resource.title,
            "snippet": "Private excerpt.",
        }])

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["citations"], [])
        self.assertEqual(AISearchCitation.objects.count(), 0)

    @patch("apps.ai_search.views.search_resources")
    def test_parser_failure_uses_advanced_fallback(
        self,
        search_resources_mock,
    ):
        self.authenticate()

        self.parser_class.return_value.parse.side_effect = RuntimeError(
            "Ollama unavailable"
        )

        search_resources_mock.return_value = {
            "query": "database",
            "count": 0,
            "page": 1,
            "page_size": 5,
            "total_pages": 1,
            "results": [],
            "suggestions": [],
            "spelling_suggestions": [],
        }

        response = self.client.post(
            self.url,
            {"query": "database"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["fallback_used"])
        self.assertEqual(
            response.data["search_mode"],
            "ADVANCED_FALLBACK",
        )
        self.assertEqual(response.data["results_count"], 0)
        self.assertEqual(AISearchQuery.objects.count(), 1)

        search_resources_mock.assert_called_once()

    @patch("apps.ai_search.views.search_resources")
    @patch("apps.ai_search.views.RetrievalService")
    def test_successful_agent_with_no_results_does_not_fallback(
        self,
        retrieval_class,
        search_resources_mock,
    ):
        self.authenticate()

        retrieval_class.return_value.search.return_value = []

        response = self.client.post(
            self.url,
            {"query": "unknown topic"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data["fallback_used"])
        self.assertEqual(response.data["search_mode"], "AGENT")
        self.assertEqual(response.data["results_count"], 0)

        search_resources_mock.assert_not_called()

    def test_history_list_returns_only_current_users_searches(self):
        self.authenticate()

        own_search = AISearchQuery.objects.create(
            user=self.user,
            query="My private search",
            response="My response",
            status="COMPLETED",
        )

        other_user = User.objects.create_user(
            username="another_ai_user",
            password="test-password-123",
        )

        AISearchQuery.objects.create(
            user=other_user,
            query="Another user's search",
            response="Private response",
            status="COMPLETED",
        )

        response = self.client.get(
            "/api/v1/ai-search/history/"
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_200_OK,
        )

        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["id"], own_search.id)
        self.assertEqual(
            response.data[0]["query"],
            "My private search",
        )
        self.assertEqual(response.data[0]["results_count"], 0)

    def test_history_detail_returns_search_and_citations(self):
        self.authenticate()

        search_query = AISearchQuery.objects.create(
            user=self.user,
            query="Database search",
            response="Database response",
            status="COMPLETED",
        )

        citation = AISearchCitation.objects.create(
            search_query=search_query,
            resource=self.resource,
            resource_file=self.resource_file,
            chunk=self.chunk,
            resource_title=self.resource.title,
            resource_file_version=self.resource_file.version,
            excerpt=self.chunk.content,
            page_number=self.chunk.page_number,
            relevance_score=0.95,
        )

        response = self.client.get(
            f"/api/v1/ai-search/history/{search_query.id}/"
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_200_OK,
        )

        self.assertEqual(
            response.data["query"],
            "Database search",
        )
        self.assertEqual(
            response.data["response"],
            "Database response",
        )
        self.assertEqual(len(response.data["citations"]), 1)

        returned_citation = response.data["citations"][0]

        self.assertEqual(returned_citation["id"], citation.id)
        self.assertEqual(
            returned_citation["resource_title"],
            self.resource.title,
        )
        self.assertEqual(
            returned_citation["excerpt"],
            self.chunk.content,
        )
        self.assertEqual(returned_citation["page_number"], 3)
        self.assertEqual(returned_citation["relevance_score"], 0.95)

    def test_user_cannot_access_another_users_search_detail(self):
        self.authenticate()

        other_user = User.objects.create_user(
            username="private_search_owner",
            password="test-password-123",
        )

        other_search = AISearchQuery.objects.create(
            user=other_user,
            query="Private search",
            response="Private response",
            status="COMPLETED",
        )

        response = self.client.get(
            f"/api/v1/ai-search/history/{other_search.id}/"
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_anonymous_user_cannot_access_history(self):
        response = self.client.get(
            "/api/v1/ai-search/history/"
        )

        self.assertIn(
            response.status_code,
            [
                status.HTTP_401_UNAUTHORIZED,
                status.HTTP_403_FORBIDDEN,
            ],
        )

    def test_history_citation_survives_chunk_deletion(self):
        self.authenticate()

        search_query = AISearchQuery.objects.create(
            user=self.user,
            query="Historical content search",
            response="Historical response",
            status="COMPLETED",
        )

        citation = AISearchCitation.objects.create(
            search_query=search_query,
            resource=self.resource,
            resource_file=self.resource_file,
            chunk=self.chunk,
            resource_title=self.resource.title,
            resource_file_version=self.resource_file.version,
            excerpt=self.chunk.content,
            page_number=self.chunk.page_number,
            relevance_score=0.95,
        )

        self.chunk.delete()

        citation.refresh_from_db()

        self.assertIsNone(citation.chunk)
        self.assertEqual(
            citation.excerpt,
            "This is an example of retrieved content.",
        )

        response = self.client.get(
            f"/api/v1/ai-search/history/{search_query.id}/"
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(len(response.data["citations"]), 1)
        self.assertIsNone(
            response.data["citations"][0]["chunk_id"]
        )
        self.assertEqual(
            response.data["citations"][0]["excerpt"],
            "This is an example of retrieved content.",
        )
