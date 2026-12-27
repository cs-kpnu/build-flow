"""
Люди: хто кого може додавати й змінювати, ролі, паролі, доступ до об'єктів.
"""

from django.contrib.auth.models import Group, User
from django.urls import reverse

from warehouse.models import AuditLog
from warehouse.roles import can_manage_person, user_role

from .base import BaseTestCase


class PeopleCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.login_staff()

    def person(self, **changes):
        return {
            "username": "petro",
            "first_name": "Петро",
            "role": "foreman",
            "warehouses": [self.wh_site.pk],
            **changes,
        }

    def add(self, **changes):
        return self.client.post(reverse("person_create"), self.person(**changes))

    def url(self, name, user):
        return reverse(name, args=[user.pk])


class CreatePersonTests(PeopleCase):
    def test_new_foreman_can_log_in_and_sees_own_object(self):
        response = self.add()
        password = response.context["password"]
        self.assertContains(response, password)
        self.assertIn("no-store", response["Cache-Control"])
        petro = User.objects.get(username="petro")
        self.assertEqual(user_role(petro), "foreman")
        self.assertFalse(petro.is_staff or petro.is_superuser)

        self.client.logout()
        self.assertTrue(self.client.login(username="petro", password=password))
        page = self.client.get(reverse("warehouse_detail", args=[self.wh_site.pk]))
        self.assertEqual(page.status_code, 200)
        page = self.client.get(reverse("warehouse_detail", args=[self.wh_main.pk]))
        self.assertEqual(page.status_code, 404)

    def test_password_never_reaches_the_audit_log(self):
        password = self.add().context["password"]
        for log in AuditLog.objects.all():
            self.assertNotIn(password, f"{log.new_value}{log.changed_fields}")
        self.assertTrue(AuditLog.objects.filter(action_type="CREATE").exists())

    def test_login_is_unique_without_case(self):
        self.add(username="FOREMAN")
        self.assertFalse(User.objects.filter(username="FOREMAN").exists())

    def test_foreman_without_objects_gets_a_warning(self):
        self.assertContains(self.add(warehouses=[]), "не має жодного об")


class RoleTests(PeopleCase):
    def test_manager_cannot_create_manager_or_admin(self):
        for role in ("manager", "admin"):
            response = self.add(role=role)
            self.assertTrue(response.context["form"].errors["role"])
        self.add(is_staff="on", is_superuser="on")
        petro = User.objects.get(username="petro")
        self.assertFalse(petro.is_staff or petro.is_superuser)

    def test_main_admin_creates_manager_but_not_admin(self):
        self.login_super()
        self.assertTrue(self.add(role="admin").context["form"].errors["role"])
        self.add(role="manager")
        self.assertEqual(user_role(User.objects.get(username="petro")), "manager")

    def test_change_of_role_replaces_the_old_one(self):
        other = Group.objects.create(name="Інша група")
        self.foreman_user.groups.add(other)
        data = self.person(username="foreman")
        for role in ("logistics", "finance", "foreman"):
            self.client.post(
                self.url("person_edit", self.foreman_user), {**data, "role": role}
            )
            user = User.objects.get(pk=self.foreman_user.pk)
            self.assertEqual(user_role(user), role)
            self.assertEqual(user.groups.count(), 2)

    def test_main_admin_takes_manager_role_away(self):
        self.login_super()
        self.client.post(
            self.url("person_edit", self.staff_user), self.person(username="manager")
        )
        self.client.force_login(User.objects.get(pk=self.staff_user.pk))
        self.assertEqual(self.client.get(reverse("people")).status_code, 403)


class ProtectedPeopleTests(PeopleCase):
    def test_manager_cannot_touch_managers_and_admin(self):
        second = User.objects.create_user("manager2", password="pass", is_staff=True)
        for person in (second, self.superuser, self.staff_user):
            old = person.password
            for name in ("person_edit", "person_password", "person_access"):
                with self.subTest(person=person.username, page=name):
                    response = self.client.post(
                        self.url(name, person), self.person(active="0")
                    )
                    self.assertEqual(response.status_code, 403)
            person.refresh_from_db()
            self.assertEqual(person.password, old)
            self.assertTrue(person.is_active)

    def test_who_manages_whom(self):
        cases = [
            (self.staff_user, self.foreman_user, True),
            (self.superuser, self.staff_user, True),
            (self.superuser, self.superuser, False),
            (self.foreman_user, self.other_user, False),
        ]
        for actor, person, expected in cases:
            with self.subTest(actor=actor.username, person=person.username):
                self.assertEqual(can_manage_person(actor, person), expected)

    def test_other_roles_have_no_access(self):
        self.login_foreman()
        for name in ("person_edit", "person_password", "person_access"):
            response = self.client.post(self.url(name, self.other_user), {})
            self.assertEqual(response.status_code, 403)


class AccessTests(PeopleCase):
    def test_new_password_replaces_the_old_one_and_ends_sessions(self):
        foreman = self.client_class()
        foreman.login(username="foreman", password="pass")
        response = self.client.post(self.url("person_password", self.foreman_user))
        self.assertEqual(foreman.get(reverse("profile")).status_code, 302)
        self.assertFalse(foreman.login(username="foreman", password="pass"))
        self.assertTrue(
            foreman.login(username="foreman", password=response.context["password"])
        )
        self.assertEqual(
            self.client.get(self.url("person_password", self.foreman_user)).status_code,
            405,
        )

    def test_switching_access_off_and_on(self):
        foreman = self.client_class()
        foreman.login(username="foreman", password="pass")
        url = self.url("person_access", self.foreman_user)
        self.client.post(url, {"active": "0"})
        self.assertEqual(foreman.get(reverse("profile")).status_code, 302)
        self.assertFalse(foreman.login(username="foreman", password="pass"))
        self.client.post(url, {"active": "1"})
        self.assertTrue(foreman.login(username="foreman", password="pass"))

    def test_taken_object_disappears_at_once(self):
        foreman = self.client_class()
        foreman.force_login(self.foreman_user)
        page = reverse("warehouse_detail", args=[self.wh_main.pk])
        self.assertEqual(foreman.get(page).status_code, 200)
        self.client.post(
            self.url("person_edit", self.foreman_user), self.person(username="foreman")
        )
        self.assertEqual(foreman.get(page).status_code, 404)
