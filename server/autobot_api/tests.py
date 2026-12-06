"""autobot_api: Message.intent / .mentions validation, the mention search's
request handling, BYO model limits, summarizer settings, summary cost and the
dashboard / messages-after plumbing (no database needed)."""

import uuid
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase
from rest_framework import serializers as drf_serializers
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate

from . import views
from .models import LLMConfig
from .serializers import (
    LLMConfigRevealSerializer,
    LLMConfigSerializer,
    MessageSerializer,
    SummarySerializer,
    UserSettingsSerializer,
)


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


# ── BYO model limits ─────────────────────────────────────────────────────────

_NEW_CONFIG = {
    'name': 'mine', 'provider': 'openai', 'api_key': 'k',
    'model_name': 'gpt-4o',
}


def _config(data, instance=None):
    serializer = LLMConfigSerializer(
        instance=instance, data=data, partial=instance is not None,
    )
    return serializer.is_valid(), serializer


class LLMConfigLimitTests(SimpleTestCase):
    def test_limits_are_optional(self):
        ok, s = _config(dict(_NEW_CONFIG))
        self.assertTrue(ok, s.errors)
        self.assertNotIn('context_window', s.validated_data)
        ok, s = _config({**_NEW_CONFIG, 'context_window': None, 'max_output_tokens': None})
        self.assertTrue(ok, s.errors)

    def test_valid_limits_are_kept(self):
        ok, s = _config({**_NEW_CONFIG, 'context_window': 131072, 'max_output_tokens': 16384})
        self.assertTrue(ok, s.errors)
        self.assertEqual(s.validated_data['context_window'], 131072)
        self.assertEqual(s.validated_data['max_output_tokens'], 16384)

    def test_out_of_range_limits_are_rejected(self):
        for field, value in (
            ('context_window', 1000), ('context_window', 20_000_000),
            ('max_output_tokens', 100), ('context_window', -5),
        ):
            ok, s = _config({**_NEW_CONFIG, field: value})
            self.assertFalse(ok, (field, value))
            self.assertIn(field, s.errors)

    def test_output_cannot_exceed_window(self):
        ok, s = _config({**_NEW_CONFIG, 'context_window': 8192, 'max_output_tokens': 16384})
        self.assertFalse(ok)
        self.assertIn('max_output_tokens', s.errors)

    def test_patch_checks_against_the_stored_value(self):
        stored = LLMConfig(
            name='mine', provider='openai', model_name='gpt-4o',
            context_window=8192,
        )
        ok, s = _config({'max_output_tokens': 16384}, instance=stored)
        self.assertFalse(ok)
        self.assertIn('max_output_tokens', s.errors)
        ok, s = _config({'max_output_tokens': 4096}, instance=stored)
        self.assertTrue(ok, s.errors)

    def test_reveal_serializer_carries_the_limits(self):
        # Autobot reads the limits from the reveal response.
        fields = set(LLMConfigRevealSerializer().fields)
        self.assertTrue({'context_window', 'max_output_tokens'} <= fields)


# ── Summarizer model setting ─────────────────────────────────────────────────

class SummarizerSettingTests(SimpleTestCase):
    def _serializer(self, user_id=1):
        request = SimpleNamespace(user=SimpleNamespace(id=user_id, is_authenticated=True))
        return UserSettingsSerializer(context={'request': request})

    def test_field_is_exposed(self):
        self.assertIn('summarizer_llm_config', self._serializer().fields)

    def test_own_config_is_accepted_and_none_clears(self):
        own = SimpleNamespace(user_id=1)
        self.assertIs(self._serializer().validate_summarizer_llm_config(own), own)
        self.assertIsNone(self._serializer().validate_summarizer_llm_config(None))

    def test_someone_elses_config_is_rejected(self):
        with self.assertRaises(drf_serializers.ValidationError):
            self._serializer().validate_summarizer_llm_config(SimpleNamespace(user_id=2))
        # The chat-model setting keeps the same rule.
        with self.assertRaises(drf_serializers.ValidationError):
            self._serializer().validate_default_llm_config(SimpleNamespace(user_id=2))


# ── Summary cost fields ──────────────────────────────────────────────────────

class SummaryCostTests(SimpleTestCase):
    def test_cost_fields_are_writable(self):
        fields = SummarySerializer().fields
        for name in ('trigger', 'provider', 'model_name', 'is_byo',
                     'prompt_tokens', 'completion_tokens', 'total_tokens'):
            self.assertIn(name, fields)
            self.assertFalse(fields[name].read_only, name)
            self.assertFalse(fields[name].required, name)   # older autobot

    def test_trigger_is_enum_bound(self):
        field = SummarySerializer().fields['trigger']
        self.assertEqual(field.run_validation('manual'), 'manual')
        with self.assertRaises(drf_serializers.ValidationError):
            field.run_validation('nightly')


# ── Dashboard: summary tokens ────────────────────────────────────────────────

def _message_qs(total=1000, prompt=800, completion=200, requests=4, admin=600, byo=400):
    qs = mock.MagicMock()
    qs.aggregate.return_value = {
        'requests': requests, 'total_tokens': total,
        'prompt_tokens': prompt, 'completion_tokens': completion,
    }
    split = {False: admin, True: byo}
    qs.filter.side_effect = lambda **kw: mock.Mock(
        aggregate=mock.Mock(return_value={'s': split[kw['is_byo']]}),
    )
    qs.exclude.return_value.values.return_value.annotate.return_value \
        .order_by.return_value = []
    return qs


class DashboardSummaryTests(SimpleTestCase):
    def test_summary_cost_is_added_to_totals_and_split(self):
        summaries = mock.MagicMock()
        summaries.aggregate.return_value = {
            'summaries': 2, 'total_tokens': 300, 'prompt_tokens': 250,
            'completion_tokens': 50, 'admin_tokens': 300, 'byo_tokens': None,
        }
        bucket = views._bucket_stats(_message_qs(), summaries)
        self.assertEqual(bucket['total_tokens'], 1300)
        self.assertEqual(bucket['prompt_tokens'], 1050)
        self.assertEqual(bucket['completion_tokens'], 250)
        self.assertEqual(bucket['admin_tokens'], 900)
        self.assertEqual(bucket['byo_tokens'], 400)
        self.assertEqual(bucket['summaries'], 2)
        self.assertEqual(bucket['summary_tokens'], 300)
        # Per-reply numbers stay about replies.
        self.assertEqual(bucket['requests'], 4)
        self.assertEqual(bucket['avg_tokens_per_request'], 250)

    def test_without_summaries_the_shape_is_unchanged(self):
        bucket = views._bucket_stats(_message_qs())
        self.assertEqual(bucket['total_tokens'], 1000)
        self.assertEqual(bucket['summaries'], 0)
        self.assertEqual(bucket['summary_tokens'], 0)


# ── Messages after a given message ───────────────────────────────────────────

class MessagesAfterTests(SimpleTestCase):
    def _list(self, query, qs):
        request = APIRequestFactory().get('/api/autobot/threads/t/messages/' + query)
        force_authenticate(request, user=mock.Mock(is_authenticated=True, pk=1, id=1))
        view = views.MessageListCreateView.as_view(throttle_classes=[])
        with mock.patch.object(views.MessageListCreateView, '_get_thread_or_404'), \
                mock.patch.object(views.MessageListCreateView, 'get_queryset',
                                  return_value=qs), \
                mock.patch.object(views, '_paginated_response') as paginate:
            paginate.return_value = Response({'data': {'total_count': 0}})
            response = view(request, thread_id='t')
        return response, paginate

    def test_bad_or_unknown_anchor_is_400(self):
        qs = mock.MagicMock()
        response, _ = self._list('?after=not-a-uuid', qs)
        self.assertEqual(response.status_code, 400)
        qs.filter.return_value.values.return_value.first.return_value = None
        response, _ = self._list(f'?after={uuid.uuid4()}', qs)
        self.assertEqual(response.status_code, 400)

    def test_anchor_limits_to_newer_messages(self):
        anchor = uuid.uuid4()
        qs = mock.MagicMock()
        newer = mock.MagicMock()
        # 1st filter: the anchor lookup; 2nd: the "newer than" cut.
        lookup = mock.MagicMock()
        lookup.values.return_value.first.return_value = {'created_at': 'T0'}
        qs.filter.side_effect = [lookup, newer]
        _, paginate = self._list(f'?after={anchor}&ordering=-created_at', qs)
        self.assertEqual(qs.filter.call_args_list[0].kwargs, {'id': anchor})
        self.assertEqual(qs.filter.call_args_list[1].kwargs, {'created_at__gt': 'T0'})
        newer.order_by.assert_called_once_with('-created_at')
        self.assertIs(paginate.call_args.args[0], newer.order_by.return_value)

    def test_without_after_nothing_is_filtered(self):
        qs = mock.MagicMock()
        _, paginate = self._list('', qs)
        qs.filter.assert_not_called()
        qs.order_by.assert_called_once_with('created_at')