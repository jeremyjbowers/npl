from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from sesame.utils import get_token, get_user

from users.models import User
from users.names import DOMAIN_IN_NAME_MESSAGE


class UserNameValidationTests(SimpleTestCase):
    def test_rejects_domain_in_first_name(self):
        user = User(
            email="bot@example.com",
            first_name="Claim Your Money jolpo.kesug.com GJ",
            last_name="Wells",
        )
        with self.assertRaises(ValidationError) as ctx:
            user.clean()
        self.assertIn("first_name", ctx.exception.message_dict)
        self.assertEqual(
            ctx.exception.message_dict["first_name"],
            [DOMAIN_IN_NAME_MESSAGE],
        )

    def test_rejects_domain_in_last_name(self):
        user = User(
            email="bot@example.com",
            first_name="Blake",
            last_name="Access Your Bonus great-site.net GJ",
        )
        with self.assertRaises(ValidationError) as ctx:
            user.clean()
        self.assertIn("last_name", ctx.exception.message_dict)

    def test_allows_ordinary_names(self):
        user = User(email="owner@example.com", first_name="St. John", last_name="O'Connor")
        user.clean()


class PasswordlessAdminUserTests(TestCase):
    """The user admin accepts a blank password and that account can sign in."""

    def setUp(self):
        self.client = Client()
        self.admin = get_user_model().objects.create_superuser(
            email="jeremyjbowers@gmail.com",
            password="secret",
        )
        self.client.force_login(self.admin)

    def test_add_page_does_not_require_a_password(self):
        page = self.client.get("/admin/users/user/add/")
        self.assertEqual(page.status_code, 200)
        form = page.context["adminform"].form
        self.assertFalse(form.fields["password"].required)
        self.assertContains(page, "Leave the password blank. Owners sign in with an email link.")
        password_row = page.content.decode().split('class="form-row field-password"', 1)[1].split(
            "form-row", 1
        )[0]
        self.assertNotIn("required", password_row)
        self.assertIn('type="password"', password_row)
        self.assertIn('autocomplete="off"', password_row)

    def test_blank_password_creates_a_passwordless_user_who_can_sign_in(self):
        response = self.client.post(
            "/admin/users/user/add/",
            {
                "email": "michaelcwagner96@gmail.com",
                "password": "",
                "first_name": "Michael",
                "last_name": "Wagner",
                "is_active": "on",
            },
        )
        if response.status_code != 302:
            self.fail(response.context["adminform"].form.errors.as_text())

        user = User.objects.get(email="michaelcwagner96@gmail.com")
        self.assertEqual(user.first_name, "Michael")
        self.assertEqual(user.last_name, "Wagner")
        self.assertTrue(user.is_active)
        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.check_password(""))
        self.assertFalse(user.check_password("secret"))
        self.assertNotEqual(user.password, "")
        self.assertTrue(user.password.startswith("!"))

        token = get_token(user)
        self.assertEqual(get_user(token), user)

        guest = Client()
        signed_in = guest.get(reverse("magic_link_verify", kwargs={"token": token}))
        self.assertEqual(signed_in.status_code, 302)
        self.assertEqual(signed_in.url, reverse("index"))
        self.assertEqual(int(guest.session["_auth_user_id"]), user.pk)

    def test_a_typed_password_is_hashed(self):
        response = self.client.post(
            "/admin/users/user/add/",
            {
                "email": "typed@example.com",
                "password": "correct-horse-battery",
                "first_name": "Typed",
                "last_name": "Owner",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(email="typed@example.com")
        self.assertTrue(user.has_usable_password())
        self.assertTrue(user.check_password("correct-horse-battery"))
        self.assertNotIn("correct-horse-battery", user.password)

    def test_domain_in_name_is_still_rejected(self):
        response = self.client.post(
            "/admin/users/user/add/",
            {
                "email": "bot@example.com",
                "password": "",
                "first_name": "Claim Your Money jolpo.kesug.com GJ",
                "last_name": "Wells",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(email="bot@example.com").exists())
        self.assertContains(response, DOMAIN_IN_NAME_MESSAGE)

    def test_editing_a_user_keeps_a_blank_password_blank(self):
        created = self.client.post(
            "/admin/users/user/add/",
            {
                "email": "michaelcwagner96@gmail.com",
                "password": "",
                "first_name": "Michael",
                "last_name": "Wagner",
                "is_active": "on",
            },
        )
        self.assertEqual(created.status_code, 302)
        user = User.objects.get(email="michaelcwagner96@gmail.com")
        stored = user.password

        changed = self.client.post(
            f"/admin/users/user/{user.pk}/change/",
            {
                "email": user.email,
                "password": "",
                "first_name": "Michael",
                "last_name": "Wagner",
                "is_active": "on",
            },
        )
        if changed.status_code != 302:
            self.fail(changed.context["adminform"].form.errors.as_text())
        user.refresh_from_db()
        self.assertEqual(user.password, stored)
        self.assertFalse(user.has_usable_password())

    def test_editing_a_user_keeps_an_existing_password(self):
        user = User.objects.create_user(email="owner@example.com", password="secret")
        stored = user.password

        changed = self.client.post(
            f"/admin/users/user/{user.pk}/change/",
            {
                "email": user.email,
                "password": "",
                "first_name": "Existing",
                "last_name": "Owner",
                "is_active": "on",
            },
        )
        if changed.status_code != 302:
            self.fail(changed.context["adminform"].form.errors.as_text())
        user.refresh_from_db()
        self.assertEqual(user.first_name, "Existing")
        self.assertEqual(user.password, stored)
        self.assertTrue(user.check_password("secret"))

        page = self.client.get(f"/admin/users/user/{user.pk}/change/")
        self.assertContains(
            page,
            "Leave blank to keep this account unchanged. Owners sign in with an email link.",
        )
        self.assertNotContains(page, "Leave the password blank. Owners sign in with an email link.")
