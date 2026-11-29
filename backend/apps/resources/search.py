from difflib import get_close_matches

from django.core.paginator import EmptyPage, Paginator
from django.db.models import F, Q, Value, TextField
from django.db.models.functions import Lower, Replace
from rest_framework.exceptions import ValidationError

from apps.access_control.models import AccessGrant
from apps.access_control.services.permissions import can_access_resource
from apps.document_processing.models import OCRJob

from .models import Resource, ResourceFile
from .services import get_accessible_resources


DIACRITICS = ("َ", "ِ", "ُ", "ً", "ٍ", "ٌ", "ّ", "ْ", "ٰ")


def normalize_text(value):
    value = str(value or "")
    value = value.replace("ي", "ی").replace("ى", "ی")
    value = value.replace("ك", "ک").replace("ـ", "")
    for mark in DIACRITICS:
        value = value.replace(mark, "")
    value = value.replace("\u200c", " ")
    return " ".join(value.split()).casefold()



def find_original_match(text, terms):
    normalized_chars = []
    original_positions = []
    previous_space = False

    for index, char in enumerate(text):
        normalized_char = normalize_text(char)
        for output_char in normalized_char:
            if output_char.isspace():
                if previous_space:
                    continue
                output_char = " "
                previous_space = True
            else:
                previous_space = False

            normalized_chars.append(output_char)
            original_positions.append(index)

    normalized_text = "".join(normalized_chars)
    positions = [
        normalized_text.find(term)
        for term in terms
        if term and normalized_text.find(term) >= 0
    ]

    if not positions:
        return text[:300]

    match_start = min(positions)
    original_start = original_positions[match_start]
    start = max(0, original_start - 100)
    end = min(len(text), start + 300)
    return text[start:end]

def normalized_db_expression(field):
    expression = F(field)
    replacements = [
        ("ي", "ی"), ("ى", "ی"), ("ك", "ک"), ("ـ", ""),
        ("\u200c", " "),
        *[(mark, "") for mark in DIACRITICS],
    ]
    for old, new in replacements:
        expression = Replace(expression, Value(old), Value(new), output_field=TextField())
    for _ in range(4):
        expression = Replace(expression, Value("  "), Value(" "), output_field=TextField())
    return Lower(expression, output_field=TextField())


def parse_integer(params, key, default=None, minimum=None, maximum=None):
    raw = params.get(key)
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValidationError({key: "Must be an integer."})
    if minimum is not None and value < minimum:
        raise ValidationError({key: f"Must be at least {minimum}."})
    if maximum is not None and value > maximum:
        raise ValidationError({key: f"Must be at most {maximum}."})
    return value


def split_values(params, key):
    values = params.getlist(key) if hasattr(params, "getlist") else params.get(key, [])
    if isinstance(values, str):
        values = values.split(",")
    return [str(value).strip() for value in values if str(value).strip()]


def resource_permissions(user, resource):
    return {
        "preview": can_access_resource(
            user, resource, AccessGrant.Operation.PREVIEW
        ),
        "read": can_access_resource(
            user, resource, AccessGrant.Operation.READ
        ),
        "download": can_access_resource(
            user, resource, AccessGrant.Operation.DOWNLOAD
        ),
    }


def access_status_label(perms):
    if perms["download"]:
        return "downloadable"
    if perms["read"]:
        return "readable"
    if perms["preview"]:
        return "previewable"
    return "metadata_only"


def search_resources(*, user, params):
    raw_query = params.get("q", "")
    query = normalize_text(raw_query)
    terms = query.split()

    page = parse_integer(params, "page", default=1, minimum=1)
    page_size = parse_integer(
        params, "page_size", default=10, minimum=1, maximum=100
    )

    year_from = parse_integer(params, "year_from", minimum=1)
    year_to = parse_integer(params, "year_to", minimum=1)
    year = parse_integer(params, "year", minimum=1)
    calendar = params.get("year_calendar", "").upper()

    if year and (year_from is not None or year_to is not None):
        raise ValidationError({
            "year": "Use year or year_from/year_to, not both."
        })

    if year is not None or year_from is not None or year_to is not None:
        if calendar not in ("GREGORIAN", "JALALI"):
            raise ValidationError({
                "year_calendar": "Choose GREGORIAN or JALALI."
            })
        if (
            year_from is not None
            and year_to is not None
            and year_from > year_to
        ):
            raise ValidationError({
                "year_to": "Must be greater than or equal to year_from."
            })

    base = (
        get_accessible_resources(user)
        .filter(status=Resource.Status.PUBLISHED)
        .select_related("category")
        .prefetch_related("authors", "tags", "files")
        .distinct()
    )

    # Search metadata and OCR independently for each term.
    # A term may match metadata OR readable OCR text.
    ocr_job_ids_by_resource = {}
    ocr_text_by_resource = {}

    if terms:
        metadata = base.annotate(
            _search_title=normalized_db_expression("title"),
            _search_publisher=normalized_db_expression("publisher"),
            _search_keywords=normalized_db_expression("keywords"),
            _search_description=normalized_db_expression("description"),
            _search_author=normalized_db_expression("authors__name"),
            _search_category=normalized_db_expression("category__name"),
            _search_tag=normalized_db_expression("tags__name"),
        )

        ocr_base = (
            OCRJob.objects
            .filter(
                status=OCRJob.Status.COMPLETED,
                resource_file__is_active=True,
                resource_file__resource__in=base,
            )
            .annotate(
                _search_text=normalized_db_expression("extracted_text")
            )
        )

        for index, term in enumerate(terms):
            metadata_ids = set(
                metadata.filter(
                    Q(_search_title__contains=term)
                    | Q(_search_publisher__contains=term)
                    | Q(_search_keywords__contains=term)
                    | Q(_search_description__contains=term)
                    | Q(_search_author__contains=term)
                    | Q(_search_category__contains=term)
                    | Q(_search_tag__contains=term)
                ).values_list("pk", flat=True)
            )

            matching_jobs = ocr_base.filter(_search_text__contains=term)
            job_rows = list(
                matching_jobs.values_list(
                    "resource_file__resource_id", "pk", "extracted_text"
                )
            )

            candidate_ocr_ids = {
                resource_id for resource_id, _, _ in job_rows
            }
            readable_ocr_ids = set()

            if candidate_ocr_ids:
                for resource in base.filter(pk__in=candidate_ocr_ids):
                    if can_access_resource(
                        user, resource, AccessGrant.Operation.READ
                    ):
                        readable_ocr_ids.add(resource.pk)

            for resource_id, job_id, extracted_text in job_rows:
                if resource_id in readable_ocr_ids:
                    ocr_job_ids_by_resource.setdefault(
                        resource_id, set()
                    ).add(job_id)
                    ocr_text_by_resource.setdefault(
                        resource_id, {}
                    )[job_id] = extracted_text

            # AND between terms, OR between metadata and OCR for each term.
            if index == 0:
                matched_ids = metadata_ids | readable_ocr_ids
            else:
                matched_ids &= metadata_ids | readable_ocr_ids

        resources = list(base.filter(pk__in=matched_ids).distinct())
    else:
        resources = list(base)

    # Category filter: OR among selected category IDs.
    category_values = split_values(params, "category")
    if category_values:
        try:
            category_ids = {int(value) for value in category_values}
        except ValueError:
            raise ValidationError({
                "category": "Category IDs must be integers."
            })
        resources = [
            item for item in resources if item.category_id in category_ids
        ]

    # Language filter: OR among selected languages.
    languages = {
        normalize_text(value) for value in split_values(params, "language")
    }
    if languages:
        resources = [
            item for item in resources
            if normalize_text(item.language) in languages
        ]

    # File type filter: OR among selected formats.
    file_types = {
        value.upper() for value in split_values(params, "file_type")
    }
    if file_types:
        allowed_types = set(ResourceFile.FileType.values)
        if not file_types.issubset(allowed_types):
            raise ValidationError({
                "file_type": "Only PDF and EPUB are supported."
            })
        resources = [
            item for item in resources
            if any(
                file.is_active and file.file_type in file_types
                for file in item.files.all()
            )
        ]

    # Publication years are compared only inside the selected calendar.
    if year is not None or year_from is not None or year_to is not None:
        lower = year if year is not None else year_from
        upper = year if year is not None else year_to
        resources = [
            item for item in resources
            if item.publication_year is not None
            and item.publication_year_calendar == calendar
            and (lower is None or item.publication_year >= lower)
            and (upper is None or item.publication_year <= upper)
        ]

    access_filter = params.get("access_status", "").strip().lower()
    valid_access_filters = {
        "", "metadata_only", "previewable", "readable", "downloadable"
    }
    if access_filter not in valid_access_filters:
        raise ValidationError({
            "access_status": "Invalid access status."
        })

    permission_map = {}
    filtered = []

    for resource in resources:
        perms = resource_permissions(user, resource)
        status = access_status_label(perms)
        if access_filter and status != access_filter:
            continue
        permission_map[resource.pk] = (perms, status)
        filtered.append(resource)

    sort = params.get("sort", "relevance" if terms else "created_at")
    allowed_sorts = {
        "relevance", "publication_year", "title", "created_at"
    }
    if sort not in allowed_sorts:
        raise ValidationError({
            "sort": "Use relevance, publication_year, title, or created_at."
        })

    if sort == "title":
        filtered.sort(
            key=lambda item: (normalize_text(item.title), item.pk)
        )
    elif sort == "publication_year":
        # Calendar is a separate grouping; years from different calendars
        # are never compared as if they belonged to one calendar.
        filtered.sort(
            key=lambda item: (
                item.publication_year_calendar or "",
                -(item.publication_year or 0),
                item.pk,
            )
        )
    elif sort == "created_at":
        filtered.sort(
            key=lambda item: (item.created_at, item.pk),
            reverse=True,
        )
    else:
        def relevance(item):
            title = normalize_text(item.title)
            publisher = normalize_text(item.publisher)
            keywords = normalize_text(item.keywords)
            description = normalize_text(item.description)
            ocr_text = normalize_text(
                " ".join(ocr_text_by_resource.get(item.pk, {}).values())
            )
            authors = " ".join(
                normalize_text(author.name)
                for author in item.authors.all()
            )
            score = 0
            for term in terms:
                score += title.count(term) * 5
                score += authors.count(term) * 4
                score += keywords.count(term) * 3
                score += publisher.count(term) * 2
                score += description.count(term)
                score += ocr_text.count(term)
            return (-score, item.pk)

        filtered.sort(key=relevance)

    paginator = Paginator(filtered, page_size)
    try:
        page_obj = paginator.page(page)
    except EmptyPage:
        raise ValidationError({
            "page": "This page does not exist. Adjust the page number or filters."
        })

    results = []
    for resource in page_obj.object_list:
        perms, status = permission_map[resource.pk]

        active_file = next(
            (file for file in resource.files.all() if file.is_active),
            None,
        )

        snippet = ""
        if terms and perms["read"]:
            matching_job_ids = ocr_job_ids_by_resource.get(resource.pk, set())
            if matching_job_ids:
                job = (
                    OCRJob.objects
                    .filter(
                        pk__in=matching_job_ids,
                        resource_file__resource=resource,
                        resource_file__is_active=True,
                        status=OCRJob.Status.COMPLETED,
                    )
                    .exclude(extracted_text="")
                    .order_by("-completed_at", "-created_at")
                    .first()
                )
                if job:
                    # Show context around a matching query term.
                    # OCR text is exposed only when READ permission is granted.
                    snippet = find_original_match(
                        job.extracted_text, terms
                    )

        results.append({
            "id": resource.pk,
            "title": resource.title,
            "authors": [
                author.name for author in resource.authors.all()
            ],
            "publisher": resource.publisher,
            "publication_year": resource.publication_year,
            "publication_year_calendar": resource.publication_year_calendar,
            "language": resource.language,
            "category": (
                {"id": resource.category_id, "name": resource.category.name}
                if resource.category_id else None
            ),
            "format": active_file.file_type if active_file else None,
            "access_status": status,
            "permissions": perms,
            "snippet": snippet,
        })

    # Suggestions are generated only from metadata visible to this user.
    suggestions = []
    spelling_suggestions = []

    if terms:
        visible_titles = list(
            base.order_by("pk").values_list("title", flat=True)[:500]
        )
        vocabulary = set()

        for title in visible_titles:
            normalized_title = normalize_text(title)
            title_tokens = normalized_title.split()
            vocabulary.update(title_tokens)

            if any(term in normalized_title for term in terms):
                suggestions.append(title)

        for term in terms:
            close = get_close_matches(
                term,
                sorted(vocabulary),
                n=1,
                cutoff=0.82,
            )
            if close and close[0] != term:
                spelling_suggestions.append({
                    "original": term,
                    "suggestion": close[0],
                })

    return {
        "query": raw_query,
        "count": paginator.count,
        "page": page,
        "page_size": page_size,
        "total_pages": paginator.num_pages,
        "results": results,
        "suggestions": list(dict.fromkeys(suggestions))[:5],
        "spelling_suggestions": spelling_suggestions[:5],
    }
