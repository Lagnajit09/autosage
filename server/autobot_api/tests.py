"""autobot_api: Message.intent / .mentions validation, the mention search's
request handling, BYO model limits, summarizer settings, summary cost and the
dashboard / messages-after plumbing (no database needed)."""

import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase
from rest_framework import serializers as drf_serializers
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate

from . import views
from .models import LLMConfig, Message, Summary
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
                     'prompt_tokens', 'completion_tokens', 'total_tokens',
                     'replaced_tokens'):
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
            'n_summaries': 2, 'sum_total': 300, 'sum_prompt': 250,
            'sum_completion': 50, 'sum_admin': 300, 'sum_byo': None,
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

    def test_summary_aggregates_resolve_against_the_real_model(self):
        # Regression: an alias named like a field (total_tokens) made the
        # filtered Sum('total_tokens') after it point at the aggregate.
        # An empty queryset resolves every expression without a DB query.
        stats = views._summary_stats(Summary.objects.none())
        self.assertEqual(stats, dict.fromkeys(
            ('summaries', 'total_tokens', 'prompt_tokens', 'completion_tokens',
             'admin_tokens', 'byo_tokens'), 0,
        ))

    def test_without_summaries_the_shape_is_unchanged(self):
        bucket = views._bucket_stats(_message_qs())
        self.assertEqual(bucket['total_tokens'], 1000)
        self.assertEqual(bucket['summaries'], 0)
        self.assertEqual(bucket['summary_tokens'], 0)


# ── Dashboard activity ───────────────────────────────────────────────────────

_NOW = datetime(2026, 12, 8, 15, 0, tzinfo=dt_timezone.utc)


def _row(role, at, thread='t1', **kw):
    base = {
        'id': uuid.uuid4(), 'thread_id': thread, 'role': role, 'created_at': at,
        'snippet': '', 'intent': None, 'mode': '', 'tool_calls': [],
        'tool_call_id': '', 'prompt_tokens': None, 'completion_tokens': None,
        'total_tokens': None, 'result_tokens': None, 'content_len': 0,
        'is_error': False, 'provider': '', 'model_name': '', 'is_byo': False,
    }
    base.update(kw)
    return base


def _tc(cid, name):
    return {'id': cid, 'type': 'function', 'function': {'name': name, 'arguments': '{}'}}


def _sec(n):
    return _NOW - timedelta(hours=1) + timedelta(seconds=n)


class DashboardActivityTests(SimpleTestCase):
    def _today_turn(self):
        return [
            _row('user', _sec(0), snippet='why did backup fail', mode='execution',
                 intent='run.investigate'),
            _row('assistant', _sec(2), tool_calls=[_tc('a', 'get_workflow_run'),
                                                   _tc('b', 'read_run_logs')],
                 prompt_tokens=900, completion_tokens=100, total_tokens=1000,
                 provider='groq', model_name='llama', is_byo=True),
            _row('tool', _sec(3), tool_call_id='a', result_tokens=300),
            _row('tool', _sec(7), tool_call_id='b', content_len=401, is_error=True),
            _row('assistant', _sec(10), prompt_tokens=1500, completion_tokens=200,
                 total_tokens=1700, content_len=50, provider='groq', model_name='llama',
                 is_byo=True),
        ]

    def test_a_request_adds_up_its_model_calls_tools_and_time(self):
        data = views.build_activity(self._today_turn(), _NOW)
        [req] = data['requests_today']
        self.assertEqual(req['message'], 'why did backup fail')
        self.assertEqual((req['mode'], req['intent']), ('execution', 'run.investigate'))
        self.assertEqual(req['duration_seconds'], 10.0)
        self.assertEqual(req['model_calls'], 2)
        self.assertEqual((req['prompt_tokens'], req['completion_tokens'], req['total_tokens']),
                         (2400, 300, 2700))
        self.assertEqual(req['tools'], [
            {'name': 'get_workflow_run', 'count': 1, 'errors': 0},
            {'name': 'read_run_logs', 'count': 1, 'errors': 1},
        ])
        self.assertTrue(req['answered'] and req['is_byo'])
        self.assertEqual(req['model'], 'llama')

    def test_tool_stats_time_tokens_errors_and_estimates(self):
        tools = {t['name']: t for t in views.build_activity(self._today_turn(), _NOW)['tools']['today']}
        run = tools['get_workflow_run']
        self.assertEqual((run['calls'], run['errors'], run['avg_seconds']), (1, 0, 1.0))
        self.assertEqual((run['result_tokens'], run['round_tokens'], run['estimated']),
                         (300, 500, False))     # round split across the 2 calls
        logs = tools['read_run_logs']
        self.assertEqual((logs['errors'], logs['avg_seconds']), (1, 4.0))
        self.assertEqual((logs['result_tokens'], logs['estimated']), (101, True))  # 401/4 ↑

    def test_windows_and_modes(self):
        old = [
            _row('user', _NOW - timedelta(days=10), thread='t0', mode='research'),
            _row('assistant', _NOW - timedelta(days=10), thread='t0',
                 tool_calls=[_tc('x', 'list_scripts')], total_tokens=100),
            _row('tool', _NOW - timedelta(days=10), thread='t0', tool_call_id='x',
                 result_tokens=50),
            _row('user', _NOW - timedelta(days=40), thread='t9'),   # no mode
        ]
        data = views.build_activity(old + self._today_turn(), _NOW)
        self.assertEqual(len(data['requests_today']), 1)     # only today's
        names = lambda span: [t['name'] for t in data['tools'][span]]
        self.assertNotIn('list_scripts', names('last_7d'))
        self.assertIn('list_scripts', names('last_30d'))
        self.assertEqual(data['modes']['today']['execution'], 1)
        self.assertEqual(data['modes']['last_30d']['research'], 1)
        self.assertEqual(data['modes']['all_time']['unknown'], 1)

    def test_requests_are_newest_first_and_capped(self):
        rows = []
        for i in range(5):
            rows.append(_row('user', _sec(i * 60), thread=f't{i}'))
        data = views.build_activity(rows, _NOW, max_requests=3)
        self.assertEqual(data['requests_today_total'], 5)
        self.assertEqual(len(data['requests_today']), 3)
        self.assertEqual(data['requests_today'][0]['thread_id'], 't4')
        # A request with no reply yet / that failed.
        self.assertFalse(data['requests_today'][0]['answered'])
        self.assertIsNone(data['requests_today'][0]['duration_seconds'])

    def test_activity_query_resolves_against_the_real_model(self):
        # Every annotation resolves (no DB hit for an empty queryset).
        self.assertEqual(list(views._activity_rows(Message.objects.none())), [])

    def test_mode_and_result_tokens_belong_to_their_roles(self):
        ok, s = _validate(mode='execution')
        self.assertTrue(ok, s.errors)
        ok, s = _validate(mode='turbo')
        self.assertFalse(ok)
        s = MessageSerializer(data={'role': 'assistant', 'content': 'x', 'mode': 'research'})
        self.assertFalse(s.is_valid())
        s = MessageSerializer(data={'role': 'tool', 'content': '{}', 'tool_call_id': 'c',
                                    'result_tokens': 12})
        self.assertTrue(s.is_valid(), s.errors)
        s = MessageSerializer(data={'role': 'user', 'content': 'x', 'result_tokens': 12})
        self.assertFalse(s.is_valid())

    def test_bucket_counts_messages(self):
        bucket = views._bucket_stats(_message_qs(total=1000), messages=2)
        self.assertEqual((bucket['messages'], bucket['avg_tokens_per_message']), (2, 500))


# ── Docs ingestion: what gets embedded ───────────────────────────────────────

class IngestEmbeddingTextTests(SimpleTestCase):
    def test_chunks_are_embedded_with_their_page_and_section(self):
        from .management.commands.ingest_docs import chunk_markdown, embedding_text

        body = "## Habits\n\n### One task per chat\n\nStart a new chat for a new topic."
        [(heading, content)] = chunk_markdown(body, "Tokens & Efficient Use")
        row = {'heading_path': heading, 'content': content}
        self.assertEqual(
            embedding_text(row),
            "Tokens & Efficient Use › Habits › One task per chat\n\n"
            "Start a new chat for a new topic.",
        )
        # Stored/returned text stays the bare section.
        self.assertEqual(content, "Start a new chat for a new topic.")

    def test_explicit_heading_anchors_are_not_part_of_the_name(self):
        from .management.commands.ingest_docs import chunk_markdown

        [(heading, _)] = chunk_markdown("## Only what it needs {#only-what}\n\ntext", "Tokens")
        self.assertEqual(heading, "Tokens › Only what it needs")

    def test_without_a_heading_the_content_is_embedded_as_is(self):
        from .management.commands.ingest_docs import embedding_text

        self.assertEqual(embedding_text({'heading_path': '', 'content': 'x'}), 'x')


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