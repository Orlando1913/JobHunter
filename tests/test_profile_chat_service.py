import unittest

from app.services.profile_chat_service import current_prompt, handle_profile_chat


class ProfileChatServiceTests(unittest.TestCase):
    def test_guided_onboarding_collects_profile_and_channels(self):
        profile, prompt = handle_profile_chat(None, "Hola")
        self.assertEqual(profile.onboarding_step, "target_roles")
        self.assertIn("cargos", prompt)

        answers = [
            "Backend Developer",
            "Python, SQL",
            "Medellín",
            "Senior",
            "Remoto",
            "WhatsApp y Telegram",
            "1.500.000 COP",
        ]
        for answer in answers:
            profile, prompt = handle_profile_chat(profile, answer)

        self.assertEqual(profile.onboarding_step, "complete")
        self.assertEqual(profile.target_roles, ["Backend Developer"])
        self.assertEqual(profile.skills, ["Python", "SQL"])
        self.assertEqual(profile.notification_channels, ["telegram", "whatsapp"])
        self.assertEqual(profile.minimum_salary, 1_500_000)
        self.assertIn("guardado", prompt)

    def test_existing_profile_can_resume_at_current_question(self):
        profile, _ = handle_profile_chat(None, "Hola")
        profile, _ = handle_profile_chat(profile, "Backend Developer")

        prompt, complete = current_prompt(profile)

        self.assertIn("habilidades", prompt)
        self.assertFalse(complete)


if __name__ == "__main__":
    unittest.main()
