"""autobot_api: Message.intent / .mentions validation and the mention
search's request handling (no database needed)."""

from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from . import views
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


_WF = {'kind': 'workflow', 'id': '4a7e0c1e-9d2b-4f7e-8a51-0d3c2b1a9f00',
       'name': 'Deploy DB'}


class MessageMentionTests(SimpleTestCase):
    def test_mentions_are_normalised(self):
        ok, s = _validate(mentions=[
            {**_WF, 'name': '  Deploy\nDB ', 'extra': 'dropped'},
            {'kind': 'server', 'id': 'abc-1', 'name': 'web-1',
             'vault_id': 'v-1', 'vault': 'Prod', 'credential_id': ''},
            {**_WF},  # duplicate
            {'kind': 'script', 'id': 42, 'name': 'backup.sh'},
        ])
        self.assertTrue(ok, s.errors)
        self.assertEqual(s.validated_data['mentions'], [
            {'kind': 'workflow', 'id': _WF['id'], 'name': 'Deploy DB'},
            {'kind': 'server', 'id': 'abc-1', 'vault_id': 'v-1',
             'name': 'web-1', 'vault': 'Prod'},
            {'kind': 'script', 'id': '42', 'name': 'backup.sh'},
        ])

    def test_empty_mentions_are_none(self):
        for extra in ({'mentions': []}, {'mentions': None}, {}):
            ok, s = _validate(**extra)
            self.assertTrue(ok, s.errors)
            self.assertIsNone(s.validated_data.get('mentions'))

    def test_bad_mentions_are_rejected(self):
        for bad in (
            'x', [1], [{'kind': 'vault', 'id': '1', 'name': 'x'}],
            [{'kind': 'script', 'id': '1; drop', 'name': 'x'}],
            [{'kind': 'script', 'id': '1', 'name': ''}],
            [{'kind': 'script', 'id': '1'}],
            [{'kind': 'script', 'id': str(i), 'name': 'x'} for i in range(9)],
        ):
            ok, s = _validate(mentions=bad)
            self.assertFalse(ok, bad)
            self.assertIn('mentions', s.errors)

    def test_only_user_messages_carry_mentions(self):
        ok, s = _validate(role='assistant', mentions=[_WF])
        self.assertFalse(ok)
        self.assertIn('mentions', s.errors)


class MentionSearchViewTests(SimpleTestCase):
    def _get(self, query=''):
        request = APIRequestFactory().get('/api/autobot/mentions/' + query)
        user = mock.Mock(is_authenticated=True, pk=1, id=1)
        force_authenticate(request, user=user)
        view = views.MentionSearchView.as_view(throttle_classes=[])
        return view(request), user

    def test_unknown_kind_is_rejected(self):
        response, _ = self._get('?kind=vault')
        self.assertEqual(response.status_code, 400)

    def test_searches_every_kind_with_clamped_inputs(self):
        calls = []

        def fake_rows(kind, user, query, limit):
            calls.append((kind, user, query, limit))
            return [{'id': '1', 'name': 'x'}], kind == 'script'

        with mock.patch.object(views, '_mention_rows', fake_rows):
            response, user = self._get('?q=' + 'a' * 100 + '&limit=500')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c[0] for c in calls], list(views.MENTION_KINDS))
        self.assertTrue(all(c[1] is user for c in calls))   # caller-scoped
        self.assertEqual({len(c[2]) for c in calls}, {64})
        self.assertEqual({c[3] for c in calls}, {20})
        data = response.data['data']
        self.assertEqual(data['more'], {
            'workflow': False, 'script': True, 'server': False,
            'credential': False,
        })

    def test_one_kind_and_default_limit(self):
        calls = []
        with mock.patch.object(
            views, '_mention_rows',
            lambda *a: calls.append(a) or ([], False),
        ):
            response, _ = self._get('?kind=Server&limit=nope')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([(c[0], c[3]) for c in calls], [('server', 5)])

    def test_anonymous_is_refused(self):
        request = APIRequestFactory().get('/api/autobot/mentions/')
        force_authenticate(request, user=AnonymousUser())
        response = views.MentionSearchView.as_view(throttle_classes=[])(request)
        self.assertIn(response.status_code, (401, 403))