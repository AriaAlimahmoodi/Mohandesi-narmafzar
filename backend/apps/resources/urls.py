from django.urls import path

from .views import (
    AuthorListCreateView,
    CategoryListCreateView,
    CategoryDetailView,
    TagListCreateView,
    TagDetailView,
    CollectionListCreateView,
    CollectionDetailView,
    ResourceListCreateView,
    ResourceDetailView,
    ResourcePublishView,
    ResourceArchiveView,
    BulkResourceRegistrationView,
    ResourceFileDownloadView,
    ResourceFileReadView,
    ResourceSearchView,
)

urlpatterns = [
    path("authors/", AuthorListCreateView.as_view(), name="author-list"),
    path("categories/", CategoryListCreateView.as_view(), name="category-list"),
    path("categories/<int:pk>/", CategoryDetailView.as_view(), name="category-detail"),
    path("tags/", TagListCreateView.as_view(), name="tag-list"),
    path("tags/<int:pk>/", TagDetailView.as_view(), name="tag-detail"),
    path("collections/", CollectionListCreateView.as_view(), name="collection-list"),
    path("collections/<int:pk>/", CollectionDetailView.as_view(), name="collection-detail"),
    path("resources/", ResourceListCreateView.as_view(), name="resource-list"),
    path("resources/bulk/", BulkResourceRegistrationView.as_view(), name="resource-bulk-register"),
    path("resources/search/", ResourceSearchView.as_view(), name="resource-search"),
    path("resources/<int:pk>/publish/", ResourcePublishView.as_view(), name="resource-publish"),
    path("resources/<int:pk>/archive/", ResourceArchiveView.as_view(), name="resource-archive"),
    path("resources/<int:pk>/", ResourceDetailView.as_view(), name="resource-detail"),
    path(
        "resources/<int:resource_id>/files/<int:file_id>/download/",
        ResourceFileDownloadView.as_view(),
        name="resource-file-download",
    ),
    path(
        "resources/<int:resource_id>/files/<int:file_id>/read/",
        ResourceFileReadView.as_view(),
        name="resource-file-read",
    ),
]
