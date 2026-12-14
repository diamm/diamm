from django.contrib.admin import SimpleListFilter


class InputFilter(SimpleListFilter):
    template = "admin/diamm_data/input_filter.html"

    def lookups(self, request, model_admin):
        return ()

    def has_output(self):
        return True

    def get_facet_counts(self, pk_attname, filtered_qs):
        return {}

    def choices(self, changelist):
        all_choice = next(super().choices(changelist))
        all_choice["query_parts"] = (
            (key, value)
            for key, values in changelist.filter_params.items()
            if key != self.parameter_name
            for value in values
        )
        yield all_choice


class SourceKeyFilter(InputFilter):
    parameter_name = "source"
    title = "Source Key"

    def queryset(self, request, queryset):
        value = self.value()
        if not value:
            return queryset
        try:
            source_id = int(value)
        except ValueError:
            return queryset.none()
        return queryset.filter(source_id=source_id)
