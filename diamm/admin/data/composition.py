from django import forms
from django.contrib import admin, messages
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models.query import Prefetch
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import path, reverse
from reversion import create_revision, set_user
from reversion.admin import VersionAdmin

from diamm.admin.forms.assign_genre import AssignGenreForm
from diamm.admin.forms.merge_compositions import MergeCompositionsForm
from diamm.admin.helpers.html import admin_change_link, html_join
from diamm.admin.merge_models import MergeConflictError, merge
from diamm.models.data.composition import Composition
from diamm.models.data.composition_bibliography import CompositionBibliography
from diamm.models.data.composition_composer import CompositionComposer
from diamm.models.data.composition_cycle import CompositionCycle
from diamm.models.data.composition_note import CompositionNote
from diamm.models.data.composition_url import CompositionURL
from diamm.models.data.item import Item


class BibliographyInline(admin.TabularInline):
    verbose_name = "Bibliography"
    verbose_name_plural = "Bibliographies"
    model = CompositionBibliography
    extra = 0
    raw_id_fields = ("bibliography",)


class ComposerInline(admin.TabularInline):
    verbose_name = "Composer"
    verbose_name_plural = "Composers"
    model = CompositionComposer
    extra = 0
    raw_id_fields = ("composer",)


class NoteInline(admin.TabularInline):
    model = CompositionNote
    extra = 0


class URLInline(admin.TabularInline):
    model = CompositionURL
    extra = 0
    verbose_name = "External edition or score"
    verbose_name_plural = "External editions and scores"


class CycleInline(admin.StackedInline):
    verbose_name = "Cycle"
    verbose_name_plural = "Cycles"
    model = CompositionCycle
    extra = 0
    raw_id_fields = ("cycle",)


class CompositionForm(forms.ModelForm):
    class Meta:
        model = Composition
        fields = "__all__"  # noqa: DJ007
        widgets = {
            "title": forms.TextInput(attrs={"size": "100"}),  # wider input
        }


class LinkedItemFormSet(forms.BaseModelFormSet):
    def add_fields(self, form, index):
        super().add_fields(form, index)
        form.fields["id"].queryset = self.get_queryset()


LINKED_ITEMS_PER_PAGE = 50
LinkedItemEditor = forms.modelformset_factory(
    Item,
    formset=LinkedItemFormSet,
    fields=(
        "fragment",
        "completeness",
        "item_title",
        "folio_start",
        "folio_end",
        "source_order",
    ),
    widgets={
        field: forms.TextInput(attrs={"size": 10})
        for field in ("item_title", "folio_start", "folio_end")
    },
    extra=0,
    edit_only=True,
    max_num=LINKED_ITEMS_PER_PAGE,
    absolute_max=LINKED_ITEMS_PER_PAGE,
    validate_max=True,
)


@admin.register(Composition)
class CompositionAdmin(VersionAdmin):
    form = CompositionForm

    save_on_top = True
    view_on_site = True
    list_display = ("id", "title", "get_composers", "appears_in", "updated")
    search_fields = ("=id", "title", "composers__composer__last_name")
    inlines = (
        ComposerInline,
        NoteInline,
        URLInline,
        CycleInline,
        BibliographyInline,
    )
    list_filter = ("anonymous", "genres")
    list_editable = ("title",)
    actions = ["merge_compositions_action", "assign_genre_action"]
    readonly_fields = ("created", "updated")

    def get_urls(self):
        return [
            path(
                "<int:pk>/items/",
                self.admin_site.admin_view(self.linked_items_view),
                name="composition-items",
            ),
        ] + super().get_urls()

    def linked_items_view(self, request, pk):
        composition = (
            self.get_queryset(request).prefetch_related(None).filter(pk=pk).first()
        )
        if composition is None:
            raise Http404
        item_admin = self.admin_site.get_model_admin(Item)
        if not self.has_change_permission(
            request, composition
        ) or not item_admin.has_change_permission(request):
            raise PermissionDenied

        queryset = composition.sources.select_related("source__archive").order_by(
            "source__archive__siglum", "source__shelfmark", "source_id", "pk"
        )
        paginator = Paginator(queryset, LINKED_ITEMS_PER_PAGE)
        page = paginator.get_page(request.GET.get("page"))
        page_ids = list(page.object_list.values_list("pk", flat=True))
        page_queryset = queryset.filter(pk__in=page_ids)
        formset = LinkedItemEditor(
            request.POST if request.method == "POST" else None,
            queryset=page_queryset,
            prefix="items",
        )

        if request.method == "POST" and formset.is_valid():
            with create_revision():
                set_user(request.user)
                formset.save()
                for item, changed_fields in formset.changed_objects:
                    item_admin.log_change(
                        request, item, [{"changed": {"fields": changed_fields}}]
                    )
            messages.success(request, "The linked items were saved.")
            url = reverse("admin:composition-items", args=(composition.pk,))
            return redirect(f"{url}?page={page.number}" if page.number > 1 else url)

        return render(
            request,
            "admin/diamm_data/composition/items.html",
            {
                **self.admin_site.each_context(request),
                "formset": formset,
                "instance": composition,
                "opts": self.model._meta,
                "page_obj": page,
                "title": f"Edit linked items: {composition}",
            },
        )

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.prefetch_related(
            Prefetch(
                "sources",
                queryset=Item.objects.select_related("source__archive").order_by(
                    "source__archive__siglum", "source__shelfmark"
                ),
            ),
            "composers__composer",
        )

    @admin.display(description="Composers", ordering="composers__composer__last_name")
    def get_composers(self, obj):
        return html_join(c.composer.full_name for c in obj.composers.all())

    def get_genres(self, obj):
        g = ", ".join([g.name for g in obj.genres.all()])
        return f"{g}"

    @admin.display(description="Appears in")
    def appears_in(self, obj) -> str | None:
        if not obj.sources.exists():
            return None

        return html_join(
            admin_change_link(
                reverse("admin:diamm_data_source_change", args=(item.source_id,)),
                item.source.display_name,
            )
            for item in obj.sources.all()
        )

    @admin.action(description="Merge Compositions")
    def merge_compositions_action(self, request, queryset):
        if "do_action" in request.POST:
            form = MergeCompositionsForm(request.POST, queryset=queryset)

            if form.is_valid():
                keep_old = form.cleaned_data["keep_old"]
                target = form.cleaned_data["target"]
                remainder = list(queryset.exclude(pk=target.pk))
                try:
                    merge(target, remainder, keep_old=keep_old)
                except MergeConflictError as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, "Objects successfully merged")
                    return None
            else:
                messages.error(request, "There was an error merging these compositions")
        else:
            form = MergeCompositionsForm(queryset=queryset)

        return render(
            request,
            "admin/composition/merge_compositions.html",
            {
                **self.admin_site.each_context(request),
                "objects": queryset,
                "form": form,
                "opts": self.model._meta,
                "title": "Merge compositions",
            },
        )

    @admin.action(description="Assign Genre to Compositions")
    def assign_genre_action(modeladmin, request, queryset):
        # If this is the second step (submitted from our intermediate page)…
        if request.POST.get("do_action"):
            form = AssignGenreForm(request.POST)
            if form.is_valid():
                genre = form.cleaned_data["genre"]
                updated: int = bulk_add_genre_to_queryset(genre, queryset)
                messages.success(request, f"{updated} compositions were updated.")
                # Returning None tells the admin “go back to the changelist”
                return None
            else:
                messages.error(request, "The submitted form was not valid.")
                # fall through to re-render the page with errors
        else:
            # First step: just show the page with the empty form
            form = AssignGenreForm()

        context = {
            **modeladmin.admin_site.each_context(request),
            "form": form,
            "objects": queryset,
            "opts": modeladmin.model._meta,
            "title": "Assign genre",
            # needed so the template can preserve the selection on POST
            "action_checkbox_name": ACTION_CHECKBOX_NAME,
            "action_name": "assign_genre_action",
        }
        return render(request, "admin/composition/assign_genre.html", context)


def bulk_add_genre_to_queryset(genre, queryset) -> int:
    through = queryset.model.genres.through
    comp_ids = list(queryset.values_list("id", flat=True))

    # Find which pairs already exist
    existing = set(
        through.objects.filter(
            genre_id=genre.id, composition_id__in=comp_ids
        ).values_list("composition_id", flat=True)
    )

    to_create = [
        through(composition_id=cid, genre_id=genre.id)
        for cid in comp_ids
        if cid not in existing
    ]

    with transaction.atomic():
        # ignore_conflicts requires Django 2.2+
        created = through.objects.bulk_create(to_create, ignore_conflicts=True)

    return len(created)
