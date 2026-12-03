"""autobot_api: Message.intent validation (no database needed)."""

from django.test import SimpleTestCase

from .serializers import MessageSerializer


def _validate(**data):
    serializer = MessageSerializer(data={'role': 'user', 'content': 'hi', **data})
    return serializer.is_valid(), serializer


class MessageIntentTests(SimpleTestCase):
    def test_user_message_keeps_a_well_formed_intent(self):
        ok, s = _validate(intent='workflow.create')
        self.assertTrue(ok, s.errors)
        self.assertEqual(s.validated_data['intent'], 'workflow.create')

    def test_empty_or_missing_intent_is_none(self):
        for extra in ({'intent': ''}, {}):
            ok, s = _validate(**extra)
            self.assertTrue(ok, s.errors)
            self.assertIsNone(s.validated_data.get('intent'))

    def test_malformed_intent_is_rejected(self):
        for bad in ('DROP TABLE', 'workflow', 'a.b', 'workflow.create.x', 'x' * 41):
            ok, s = _validate(intent=bad)
            self.assertFalse(ok, bad)
            self.assertIn('intent', s.errors)

    def test_only_user_messages_carry_an_intent(self):
        ok, s = _validate(role='assistant', intent='workflow.create')
        self.assertFalse(ok)
        self.assertIn('intent', s.errors)
