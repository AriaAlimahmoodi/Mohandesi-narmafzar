
from dataclasses import dataclass
from uuid import UUID

from apps.access_control.models import AccessGrant
from apps.access_control.services.permissions import can_access_resource
from apps.ai_search.models import ResourceChunk
from apps.ai_search.services.embedding import OllamaEmbeddingService
from apps.ai_search.services.vector_store import QdrantService
from apps.resources.models import Resource
from apps.resources.search import apply_resource_filters, sort_resources


CANDIDATE_BATCH_SIZE = 20
MAX_CANDIDATES = 100
MAX_QDRANT_SEARCH_REQUESTS = MAX_CANDIDATES // CANDIDATE_BATCH_SIZE


@dataclass
class RetrievedChunk:
    chunk: ResourceChunk
    score: float | None


class RetrievalService:
    def __init__(self):
        self.embedding_service = None
        self.vector_store = None

    def search(self, user, query, limit=5, filters=None):
        if not getattr(user, "is_authenticated", False):
            return []

        if not user.is_active:
            return []

        query = query.strip()

        if not query:
            raise ValueError("Search query cannot be empty.")

        if limit < 1 or limit > 20:
            raise ValueError("Limit must be between 1 and 20.")

        self.embedding_service = OllamaEmbeddingService()
        self.vector_store = QdrantService()

        filters = filters or {}
        sort = filters.get("sort") or "relevance"
        # Validate sort even when Qdrant returns no candidates.
        sort_resources([], sort)

        query_vector = self.embedding_service.embed(query)
        accepted = []
        # ResourceChunk.qdrant_point_id is unique and stable across searches.
        # Keep the first occurrence so repeated Qdrant pages cannot inflate
        # the accepted count or replace the original relevance position.
        seen_point_ids = set()
        request_count = 0
        offset = 0

        while (
            request_count < MAX_QDRANT_SEARCH_REQUESTS
            and offset < MAX_CANDIDATES
        ):
            batch_limit = min(CANDIDATE_BATCH_SIZE, MAX_CANDIDATES - offset)
            points = self.vector_store.search(
                vector=query_vector,
                limit=batch_limit,
                offset=offset,
            )
            request_count += 1
            offset += len(points)

            point_ids = []
            points_by_id = {}
            for point in points:
                try:
                    point_id = UUID(str(point.id))
                except (ValueError, TypeError, AttributeError):
                    continue
                if point_id in seen_point_ids:
                    continue
                seen_point_ids.add(point_id)
                point_ids.append(point_id)
                points_by_id[point_id] = point

            if point_ids:
                rows = list(
                    ResourceChunk.objects.filter(
                        qdrant_point_id__in=point_ids,
                        resource_file__is_active=True,
                    ).values_list(
                        "id", "qdrant_point_id", "resource_file__resource_id"
                    )
                )
                resource_ids = {row[2] for row in rows}
                resources = list(
                    Resource.objects.filter(pk__in=resource_ids)
                    .select_related("category")
                    .prefetch_related("files")
                )
                filtered_resources = apply_resource_filters(resources, filters)
                allowed_resource_ids = {
                    resource.pk
                    for resource in filtered_resources
                    if can_access_resource(
                        user,
                        resource,
                        AccessGrant.Operation.READ,
                    )
                }

                row_by_point_id = {row[1]: row for row in rows}
                authorized_rows = [
                    row_by_point_id[point_id]
                    for point_id in point_ids
                    if point_id in row_by_point_id
                    and row_by_point_id[point_id][2] in allowed_resource_ids
                ]
                # Fetch chunk content only after the resource's READ permission
                # has been checked.
                chunks = ResourceChunk.objects.filter(
                    pk__in=[row[0] for row in authorized_rows]
                ).select_related("resource_file", "resource_file__resource")
                chunks_by_id = {chunk.pk: chunk for chunk in chunks}
                accepted.extend(
                    RetrievedChunk(
                        chunk=chunks_by_id[row[0]],
                        score=getattr(points_by_id[row[1]], "score", None),
                    )
                    for row in authorized_rows
                    if row[0] in chunks_by_id
                )

            # Qdrant ranks relevance results, so stop once enough authorized
            # results are available. Other sorts need the bounded candidate set.
            if sort == "relevance" and len(accepted) >= limit:
                break
            if len(points) < batch_limit:
                break

        if sort == "relevance":
            return accepted[:limit]

        resources_by_id = {}
        for result in accepted:
            resource = result.chunk.resource_file.resource
            resources_by_id[resource.pk] = resource
        ordered_resources = sort_resources(resources_by_id.values(), sort)
        rank_by_resource = {
            resource.pk: index for index, resource in enumerate(ordered_resources)
        }
        accepted.sort(key=lambda result: rank_by_resource.get(
            result.chunk.resource_file.resource_id, len(rank_by_resource)
        ))
        return accepted[:limit]
