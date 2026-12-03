from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle

class WorkflowBurstThrottle(UserRateThrottle):
    scope = 'workflow_burst'

class WorkflowSustainedThrottle(UserRateThrottle):
    scope = 'workflow_sustained'

class WorkflowCreateThrottle(UserRateThrottle):
    scope = 'workflow_create'

class ScriptBurstThrottle(UserRateThrottle):
    scope = 'script_burst'

class ScriptSustainedThrottle(UserRateThrottle):
    scope = 'script_sustained'

class ScriptCreateThrottle(UserRateThrottle):
    scope = 'script_create'

class VaultBurstThrottle(UserRateThrottle):
    scope = 'vault_burst'

class VaultSustainedThrottle(UserRateThrottle):
    scope = 'vault_sustained'

class VaultCreateThrottle(UserRateThrottle):
    scope = 'vault_create'

class ExecutionBurstThrottle(UserRateThrottle):
    scope = 'execution_burst'

class ExecutionSustainedThrottle(UserRateThrottle):
    scope = 'execution_sustained'

class LibraryBurstThrottle(UserRateThrottle):
    scope = 'library_burst'

class LibrarySustainedThrottle(UserRateThrottle):
    scope = 'library_sustained'

class LibraryForkThrottle(UserRateThrottle):
    scope = 'library_fork'


# ── Autobot (T04+) ────────────────────────────────────────────────────────
# Scopes apply to all /api/autobot/* endpoints. The dedicated
# AutobotMessageCreateThrottle is wired in T13+ when SSE chat lands —
# isolating it lets us tighten message-creation throttle later without
# affecting CRUD on threads / configs / settings.
class AutobotBurstThrottle(UserRateThrottle):
    scope = 'autobot_burst'

class AutobotSustainedThrottle(UserRateThrottle):
    scope = 'autobot_sustained'

class AutobotMessageCreateThrottle(UserRateThrottle):
    scope = 'autobot_message_create'

# The composer's "@" search fires as the user types (debounced), so it gets
# its own, roomier budget instead of sharing autobot_burst / _sustained.
class AutobotMentionBurstThrottle(UserRateThrottle):
    scope = 'autobot_mention_burst'

class AutobotMentionSustainedThrottle(UserRateThrottle):
    scope = 'autobot_mention_sustained'


# Sage conversations (sage_api): a turn is one write, opening /sessions a
# couple of reads; summaries are rare.
class SageBurstThrottle(UserRateThrottle):
    scope = 'sage_burst'

class SageSustainedThrottle(UserRateThrottle):
    scope = 'sage_sustained'


class HttpTriggerThrottle(SimpleRateThrottle):
    """Throttle public HTTP trigger calls per trigger_token (no auth user)."""
    scope = 'http_trigger'

    def get_cache_key(self, request, view):
        token = view.kwargs.get('trigger_token') if hasattr(view, 'kwargs') else None
        if not token:
            return None
        return self.cache_format % {'scope': self.scope, 'ident': token}


class _ClientIpThrottle(SimpleRateThrottle):
    """Per-IP throttle keyed on the address nginx saw (X-Real-IP), which a
    client can't spoof the way it can prepend entries to X-Forwarded-For."""

    def get_cache_key(self, request, view):
        from users.cli_sessions import client_ip

        return self.cache_format % {
            'scope': self.scope,
            'ident': client_ip(request) or self.get_ident(request),
        }


class CliAuthStartThrottle(_ClientIpThrottle):
    """Public: starting a `sagex auth login` (creates a pending request)."""
    scope = 'cli_auth_start'


class CliAuthPollThrottle(_ClientIpThrottle):
    """Public: the CLI polling for its key while the user approves."""
    scope = 'cli_auth_poll'


class CliAuthReviewThrottle(UserRateThrottle):
    """Signed-in user looking up / approving / denying a login code."""
    scope = 'cli_auth_review'


class CliTokenCreateThrottle(UserRateThrottle):
    """Signed-in user creating a SageCode access token (for CI)."""
    scope = 'cli_token_create'


class DocsSearchThrottle(SimpleRateThrottle):
    """Throttle the public docs-search endpoint per client IP (no auth user).

    Defense-in-depth on top of the X-Internal-Secret gate: even a leaked secret
    can't be used to hammer the endpoint. Keyed by IP via the throttle base's
    `get_ident` (honors XFF when configured)."""
    scope = 'docs_search'

    def get_cache_key(self, request, view):
        return self.cache_format % {
            'scope': self.scope,
            'ident': self.get_ident(request),
        }
