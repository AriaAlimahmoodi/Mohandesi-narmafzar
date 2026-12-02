import logging

from django.db import transaction
from django.db.models import Prefetch
from django.http import QueryDict

from rest_framework import serializers, status
from rest_framework.generics import ListAPIView, RetrieveAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.utils import extend_schema, inline_serializer

from apps.ai_search.models import (
    AISearchQuery,
    AISearchCitation,
)
from apps.ai_search.serializers import (
    AISearchRequestSerializer,
    AISearchHistoryListSerializer,
    AISearchHistoryDetailSerializer,
)
from apps.ai_search.services.intent_parser import OllamaIntentParser
from apps.ai_search.services.retrieval import RetrievalService
from apps.resources.models import ResourceFile
from apps.resources.search import search_resources
from apps.resources.services import get_accessible_resources


logger = logging.getLogger(__name__)


class AISearchView(APIView):
    permission_classes = [IsAuthenticated]

    @staticmethod
    def _build_fallback_params(query, filters, limit):
        params = QueryDict("", mutable=True)
        params["q"] = query
        params["page"] = "1"
        params["page_size"] = str(limit)

        multi_value_filters = {
            "category": ("category", "category_ids"),
            "language": ("language", "languages"),
            "file_type": ("file_type", "file_types"),
        }

        scalar_filters = {
            "year",
            "year_from",
            "year_to",
            "year_calendar",
            "sort",
        }

        for target_key, source_keys in multi_value_filters.items():
            values = next(
                (filters.get(key) for key in source_keys if filters.get(key)),
                None,
            )
            if isinstance(values, str):
                values = [values]
            if isinstance(values, (list, tuple)) and values:
                params.setlist(target_key, [str(value) for value in values])

        for key in scalar_filters:
            value = filters.get(key)
            if value is not None:
                params[key] = str(value)

        return params

    def _run_fallback(self, user, query, filters, limit):
        params = self._build_fallback_params(
            query=query,
            filters=filters,
            limit=limit,
        )

        return search_resources(
            user=user,
            params=params,
        )

    @staticmethod
    def _build_fallback_answer(results):
        if not results:
            return (
                "The advanced search did not find sufficient evidence "
                "for this query."
            )

        sections = []

        for item in results:
            resource_id = item.get("id")
            title = item.get("title") or "Untitled resource"
            snippet = item.get("snippet") or ""

            section = (
                f"[Resource: {resource_id}]\n"
                f"Title: {title}"
            )

            if snippet:
                section += f"\nExcerpt: {snippet}"

            sections.append(section)

        return (
            "The following resources matched your request "
            "through advanced search:\n\n"
            + "\n\n".join(sections)
        )

    @staticmethod
    def _save_agent_citations(search_query, results):
        citations = []

        for item in results:
            chunk = item.chunk
            resource_file = chunk.resource_file
            resource = resource_file.resource

            citations.append(
                AISearchCitation(
                    search_query=search_query,
                    resource=resource,
                    resource_file=resource_file,
                    chunk=chunk,
                    resource_title=resource.title,
                    resource_file_version=resource_file.version,
                    excerpt=chunk.content,
                    page_number=chunk.page_number,
                    relevance_score=item.score,
                )
            )

        AISearchCitation.objects.bulk_create(citations)

        return [
            {
                "resource_id": item.chunk.resource_file.resource_id,
                "resource_title": item.chunk.resource_file.resource.title,
                "resource_file_id": item.chunk.resource_file_id,
                "page_number": item.chunk.page_number,
                "chunk_id": item.chunk.id,
                "relevance_score": item.score,
                "excerpt": item.chunk.content,
            }
            for item in results
        ]

    @staticmethod
    def _save_fallback_citations(search_query, results, user):
        citations = []
        citation_data = []

        resource_ids = {
            item.get("id") for item in results
            if item.get("id") is not None
        }
        resources_by_id = get_accessible_resources(user).filter(
            pk__in=resource_ids
        ).in_bulk()

        file_ids = {
            item.get("resource_file_id") for item in results
            if item.get("resource_file_id") is not None
        }
        files_by_id = {
            resource_file.pk: resource_file
            for resource_file in ResourceFile.objects.filter(
                pk__in=file_ids,
                resource_id__in=resources_by_id,
                is_active=True,
            )
        }

        for item in results:
            resource_id = item.get("id")
            resource = resources_by_id.get(resource_id)
            if resource is None:
                continue

            resource_file = files_by_id.get(item.get("resource_file_id"))
            if (
                resource_file is not None
                and resource_file.resource_id != resource.pk
            ):
                resource_file = None

            resource_title = (
                item.get("title")
                or (resource.title if resource is not None else "")
            )
            excerpt = item.get("snippet") or ""

            citations.append(
                AISearchCitation(
                    search_query=search_query,
                    resource=resource,
                    resource_file=resource_file,
                    chunk=None,
                    resource_title=resource_title,
                    resource_file_version=(
                        resource_file.version
                        if resource_file is not None
                        else None
                    ),
                    excerpt=excerpt,
                    page_number=None,
                    relevance_score=None,
                )
            )

            citation_data.append(
                {
                    "resource_id": resource_id,
                    "resource_title": resource_title,
                    "resource_file_id": (
                        resource_file.id
                        if resource_file is not None
                        else None
                    ),
                    "page_number": None,
                    "chunk_id": None,
                    "relevance_score": None,
                    "excerpt": excerpt,
                }
            )

        AISearchCitation.objects.bulk_create(citations)

        return citation_data

    @extend_schema(
        request=AISearchRequestSerializer,
        responses={
            200: inline_serializer(
                name="AISearchResponse",
                fields={
                    "search_id": serializers.IntegerField(),
                    "query": serializers.CharField(),
                    "answer": serializers.CharField(),
                    "citations": serializers.ListField(
                        child=inline_serializer(
                            name="AISearchCitationResponse",
                            fields={
                                "resource_id": serializers.IntegerField(),
                                "resource_title": serializers.CharField(),
                                "resource_file_id": serializers.IntegerField(
                                    allow_null=True
                                ),
                                "page_number": serializers.IntegerField(
                                    allow_null=True
                                ),
                                "chunk_id": serializers.IntegerField(
                                    allow_null=True
                                ),
                                "relevance_score": serializers.FloatField(
                                    allow_null=True
                                ),
                                "excerpt": serializers.CharField(),
                            },
                        )
                    ),
                    "results_count": serializers.IntegerField(),
                    "search_mode": serializers.CharField(),
                    "fallback_used": serializers.BooleanField(),
                    "notice": serializers.CharField(allow_null=True),
                    "think": serializers.BooleanField(),
                },
            ),
            503: inline_serializer(
                name="AISearchUnavailableResponse",
                fields={"detail": serializers.CharField()},
            ),
        },
    )
    def post(self, request):
        serializer = AISearchRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        query_text = serializer.validated_data["query"]
        limit = serializer.validated_data["limit"]
        think = serializer.validated_data["think"]

        search_query_text = query_text
        filters = {}
        search_mode = "AGENT"
        fallback_used = False
        notice = None
        results = None
        fallback_results = None

        try:
            parsed_intent = OllamaIntentParser().parse(
                query=query_text,
                think=think,
            )
            search_query_text = parsed_intent["query"]
            filters = parsed_intent["filters"]

        except Exception:
            logger.exception("AI search intent parsing failed.")
            fallback_used = True

        if not fallback_used:
            try:
                results = RetrievalService().search(
                    user=request.user,
                    query=search_query_text,
                    limit=limit,
                    filters=filters,
                )
            except Exception:
                logger.exception("AI search retrieval failed.")
                fallback_used = True

        if fallback_used:
            search_mode = "ADVANCED_FALLBACK"
            notice = (
                "AI-powered search is temporarily unavailable. "
                "Your request was processed using advanced search instead."
            )

            try:
                fallback_data = self._run_fallback(
                    user=request.user,
                    query=search_query_text,
                    filters=filters,
                    limit=limit,
                )
                fallback_results = fallback_data.get("results", [])

            except Exception:
                logger.exception("Advanced search fallback failed.")
                return Response(
                    {
                        "detail": (
                            "AI search and advanced fallback are "
                            "temporarily unavailable."
                        )
                    },
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            answer = self._build_fallback_answer(fallback_results)

        elif results:
            answer = "\n\n".join(
                (
                    f"[Resource: {item.chunk.resource_file.resource_id}, "
                    f"Page: {item.chunk.page_number}]\n"
                    f"{item.chunk.content}"
                )
                for item in results
            )

        else:
            answer = (
                "The AI search did not find sufficient evidence "
                "for this query."
            )

        with transaction.atomic():
            search_query = AISearchQuery.objects.create(
                user=request.user,
                query=query_text,
                response=answer,
                status="COMPLETED",
                search_mode=search_mode,
            )

            if fallback_used:
                citation_data = self._save_fallback_citations(
                    search_query=search_query,
                    results=fallback_results,
                    user=request.user,
                )
            else:
                citation_data = self._save_agent_citations(
                    search_query=search_query,
                    results=results,
                )

        return Response(
            {
                "search_id": search_query.id,
                "query": query_text,
                "answer": answer,
                "citations": citation_data,
                "results_count": len(citation_data),
                "search_mode": search_mode,
                "fallback_used": fallback_used,
                "notice": notice,
                "think": think,
            },
            status=status.HTTP_200_OK,
        )


class AISearchHistoryListView(ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = AISearchHistoryListSerializer

    def get_queryset(self):
        return (
            AISearchQuery.objects
            .filter(user=self.request.user)
            .prefetch_related("citations")
            .order_by("-created_at")
        )


class AISearchHistoryDetailView(RetrieveAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = AISearchHistoryDetailSerializer

    def get_queryset(self):
        return (
            AISearchQuery.objects
            .filter(user=self.request.user)
            .prefetch_related(
                Prefetch(
                    "citations",
                    queryset=AISearchCitation.objects.order_by("id"),
                )
            )
        )
