from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission
from django.contrib.sites.models import Site
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from model_bakery import baker

from diamm.models.data.composition_url import CompositionURLTypeChoices
from diamm.models.data.item import Item


@override_settings(DEBUG=False, DATA_UPLOAD_MAX_NUMBER_FIELDS=1000)
class CompositionAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Site.objects.create(domain="testserver", name="Test server")
        Site.objects.clear_cache()
        cls.user = baker.make(
            "diamm_site.CustomUserModel",
            is_active=True,
            is_staff=True,
            is_superuser=True,
        )
        cls.composition = baker.make("diamm_data.Composition", title="A composition")
        cls.url = reverse(
            "admin:diamm_data_composition_change", args=[cls.composition.pk]
        )

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.user)

    def test_add_edition_to_composition_with_many_linked_items(self):
        source = baker.make("diamm_data.Source")
        Item.objects.bulk_create(
            Item(composition=self.composition, source=source) for _ in range(100)
        )

        form_page = self.client.get(self.url)
        item_url = reverse("admin:composition-items", args=[self.composition.pk])
        self.assertContains(form_page, f'href="{item_url}"')
        self.assertNotContains(form_page, 'name="sources-TOTAL_FORMS"')
        self.assertLess(form_page.content.count(b'name="'), 1000)

        edition_url = "https://example.com/edition"
        payload = {
            "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
            "title": self.composition.title,
            "_continue": "Save and continue editing",
            "links-0-type": str(CompositionURLTypeChoices.EDITION.value),
            "links-0-link": edition_url,
        }
        for inline in form_page.context["inline_admin_formsets"]:
            formset = inline.formset
            for field, value in formset.management_form.initial.items():
                payload[f"{formset.prefix}-{field}"] = str(value)
        payload["links-TOTAL_FORMS"] = "1"

        response = self.client.post(self.url, payload)

        self.assertRedirects(response, self.url)
        self.assertEqual(self.composition.links.get().link, edition_url)
        self.assertEqual(self.composition.sources.count(), 100)

    def test_linked_items_are_scoped_and_paginated(self):
        source = baker.make("diamm_data.Source")
        linked = Item.objects.bulk_create(
            Item(composition=self.composition, source=source) for _ in range(51)
        )
        unrelated = baker.make("diamm_data.Item", source=source)
        item_url = reverse("admin:composition-items", args=[self.composition.pk])
        first_page = self.client.get(item_url)
        self.assertEqual(len(first_page.context["formset"].forms), 50)
        self.assertLess(first_page.content.count(b'name="'), 1000)

        item_url += "?page=2"
        second_page = self.client.get(item_url)
        formset = second_page.context["formset"]
        self.assertEqual([form.instance.pk for form in formset.forms], [linked[-1].pk])
        self.assertEqual(second_page.context["page_obj"].paginator.count, 51)
        self.assertContains(
            second_page,
            f"{reverse('admin:diamm_data_item_add')}?composition={self.composition.pk}",
        )

        payload = {
            "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "1",
            "items-0-id": str(linked[-1].pk),
            "items-0-folio_start": "5r",
        }
        self.assertRedirects(self.client.post(item_url, payload), item_url)
        linked[-1].refresh_from_db()
        self.assertEqual(linked[-1].folio_start, "5r")
        self.assertTrue(
            LogEntry.objects.filter(
                user=self.user, object_id=str(linked[-1].pk)
            ).exists()
        )
        for item in (linked[0], unrelated):
            with self.subTest(item=item.pk):
                payload["items-0-id"] = str(item.pk)
                response = self.client.post(item_url, payload)
                self.assertEqual(response.status_code, 200)
                self.assertIn("id", response.context["formset"].forms[0].errors)
                item.refresh_from_db()
                self.assertIsNone(item.folio_start)

    def test_access_requires_both_change_permissions(self):
        staff_user = baker.make(
            "diamm_site.CustomUserModel", is_active=True, is_staff=True
        )
        staff_user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="diamm_data", codename="change_composition"
            )
        )
        self.client.force_login(staff_user)
        self.assertNotContains(self.client.get(self.url), "Edit linked items")
        item_url = reverse("admin:composition-items", args=[self.composition.pk])
        self.assertEqual(self.client.get(item_url).status_code, 403)

    def test_oversized_multipart_request_returns_bad_request(self):
        self.client.get(self.url)
        payload = {f"field-{i}": "value" for i in range(1001)}
        payload["csrfmiddlewaretoken"] = self.client.cookies["csrftoken"].value

        response = self.client.post(self.url, payload)

        self.assertContains(response, "Bad Request", status_code=400)
