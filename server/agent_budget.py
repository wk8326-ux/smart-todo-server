"""Per-request budget admission and accounting; imported only with the optional AI SDK."""
from contextlib import asynccontextmanager
from dataclasses import asdict, is_dataclass
import json
import time

from pydantic_ai.models.wrapper import WrapperModel

DEFAULT_DAILY_TOKEN_LIMIT = 2_000_000


class DailyBudgetExceeded(Exception):
    pass


def token_limit(account):
    try:
        return max(0, int(account.get('daily_token_limit', DEFAULT_DAILY_TOKEN_LIMIT)))
    except (TypeError, ValueError):
        return DEFAULT_DAILY_TOKEN_LIMIT


def _json_default(value):
    if is_dataclass(value):
        return asdict(value)
    return str(value)


class BudgetedModel(WrapperModel):
    """Conservative UTF-8 input allowance + capped completion, shared SQLite reservation.

    Local admission bounds are not a guarantee about a gateway's private tokenizer,
    hidden reasoning, or billing. Unknown usage stays charged conservatively.
    """

    def __init__(self, wrapped, *, deps, model_name, effort, call_kind, history_processor=None):
        super().__init__(wrapped)
        self.deps = deps
        self.model_name_for_log = model_name
        self.effort = effort
        self.call_kind = call_kind
        self.history_processor = history_processor

    def _reserve(self, messages, settings, parameters):
        if self.deps.cancel_event.is_set():
            raise DailyBudgetExceeded('cancelled')
        if self.deps.chat_store is None:
            # A configured budget must never silently degrade to unmetered calls.
            raise DailyBudgetExceeded('accounting_unavailable')
        account = self.deps.account
        if self.deps.storage is not None:
            accounts = self.deps.storage.get_lan_access_config().get('accounts') or []
            account = next((a for a in accounts if a.get('id') == self.deps.account_id), account)
        limit = token_limit(account)
        # Includes messages, tool schemas and runtime instructions; serialized bytes
        # deliberately overestimate normal text tokens. Do not log this payload.
        payload = json.dumps([messages, parameters], default=_json_default, ensure_ascii=False)
        input_estimate = (len(payload.encode('utf-8')) // 2) + 1024
        settings = dict(settings or {})
        # Only enforce an explicit max_tokens ceiling when a daily quota is tight.
        # Otherwise omit max_tokens so each upstream model uses its full native output window
        # without triggering provider-specific max_tokens HTTP 400 errors or artificial 4K cutoffs.
        reserve_out = int(settings.get('max_tokens') or 16384)
        lid, allowed_out = self.deps.chat_store.reserve_token_budget(
            account_id=self.deps.account_id, limit=limit, input_estimate=input_estimate,
            output_limit=reserve_out, username=self.deps.username, project_id=self.deps.project_id,
            thread_id=self.deps.thread_id, model=self.model_name_for_log,
            effort=self.effort, call_kind=self.call_kind,
        )
        if not lid:
            raise DailyBudgetExceeded('insufficient_budget')
        if limit > 0 and allowed_out < reserve_out:
            settings['max_tokens'] = max(1, allowed_out)
        elif 'max_tokens' in settings and limit == 0:
            settings.pop('max_tokens', None)
        return lid, settings

    def _settle(self, lid, response, *, complete, status, started):
        usage = getattr(response, 'usage', None)
        in_tokens = int(getattr(usage, 'input_tokens', 0) or 0)
        out_tokens = int(getattr(usage, 'output_tokens', 0) or 0)
        parts = getattr(response, 'parts', []) or []
        self.deps.chat_store.settle_token_budget(
            lid, usage={'input_tokens': in_tokens, 'output_tokens': out_tokens,
                        'cached_tokens': int(getattr(usage, 'cache_read_tokens', 0) or 0),
                        'total_tokens': in_tokens + out_tokens,
                        'tool_calls': sum(getattr(p, 'part_kind', '') == 'tool-call' for p in parts)},
            complete=complete and in_tokens + out_tokens > 0, status=status,
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    async def request(self, messages, model_settings, model_request_parameters):
        if self.history_processor is not None:
            messages = self.history_processor(messages)
        lid, settings = self._reserve(messages, model_settings, model_request_parameters)
        started, response, complete = time.monotonic(), None, False
        try:
            response = await self.wrapped.request(messages, settings, model_request_parameters)
            complete = True
            return response
        finally:
            self._settle(lid, response, complete=complete, status='ok' if complete else 'interrupted', started=started)

    @asynccontextmanager
    async def request_stream(self, messages, model_settings, model_request_parameters, run_context=None):
        if self.history_processor is not None:
            messages = self.history_processor(messages)
        lid, settings = self._reserve(messages, model_settings, model_request_parameters)
        started, stream, complete = time.monotonic(), None, False
        try:
            async with self.wrapped.request_stream(messages, settings, model_request_parameters, run_context) as stream:
                yield stream
                complete = True
        finally:
            self._settle(lid, stream.get() if stream is not None else None,
                         complete=complete, status='ok' if complete else 'interrupted', started=started)
