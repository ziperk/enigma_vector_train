"""Классификация для чата с резервной моделью и для пакетной проверки Jev."""

import asyncio
import logging
import math
import os
from collections.abc import Mapping
from time import monotonic, time

import httpx

from support_agent.classification_prompt import Classification, model_context
from support_agent.model_providers import (
    LowConfidence, ModelProvider, apply_focus, fallback_provider, focus_clarification, needs_focus_check, primary_provider,
)


logger = logging.getLogger("uvicorn.error")
MAX_CHAT_TIMEOUT = 6.0


def _chat_timeout() -> float:
    try:
        seconds = float(os.getenv("CHAT_TIMEOUT_SECONDS", "6"))
    except ValueError:
        return MAX_CHAT_TIMEOUT
    if not math.isfinite(seconds) or seconds <= 0:
        return MAX_CHAT_TIMEOUT
    return max(1.0, min(seconds, MAX_CHAT_TIMEOUT))


CHAT_TIMEOUT = _chat_timeout()
FALLBACK_DELAY = 1.5
# При сокращённом дедлайне оставляем время и классификации, и обработчику.
HANDLER_RESERVE = CHAT_TIMEOUT * (2.0 / MAX_CHAT_TIMEOUT)
FLASH_HANDLER_RESERVE = CHAT_TIMEOUT * (1.65 / MAX_CHAT_TIMEOUT)
DEFAULT_MIN_CONFIDENCE = 0.75
PROVIDER_ATTEMPTS = 4
CHAT_RETRY_DELAY = 0.1
BATCH_TIMEOUT = 5.0
BATCH_CONCURRENCY = 3


class ClassificationUnavailable(ValueError):
    """В пределах бюджета времени получить валидную классификацию не удалось."""


def _min_confidence() -> float:
    configured = os.getenv("JEV_MIN_CONFIDENCE")
    if configured:
        try:
            threshold = float(configured)
            if 0 <= threshold <= 1:
                return threshold
        except ValueError:
            pass
        logger.warning("JEV_MIN_CONFIDENCE must be in [0, 1]; using %.2f", DEFAULT_MIN_CONFIDENCE)
    return DEFAULT_MIN_CONFIDENCE


def _provider_error_code(response: httpx.Response) -> str:
    # Журнал допускает только известные коды ошибок провайдера.
    try:
        details = response.json()
    except (ValueError, RecursionError):
        return "unknown"
    error = details.get("error") if isinstance(details, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if code in ("invalid_api_key", "model_not_found", "insufficient_quota",
                "rate_limit_exceeded", "unsupported_parameter", "unsupported_value"):
        return code
    return "unknown"


def _retryable_status(status: int) -> bool:
    return status in (408, 429) or 500 <= status < 600


async def _predict_with_retries(client: httpx.AsyncClient, provider: ModelProvider, context: dict,
                                deadline: float, min_confidence: float | None,
                                attempts: list[dict] | None, interactive: bool) -> tuple[Classification | None, str, dict | None]:
    reason = "none"
    for attempt in range(1, PROVIDER_ATTEMPTS + 1):
        start = monotonic()
        if deadline <= start:
            reason = "budget"
            break
        usage = {}
        result = None
        retryable = False
        record = None
        http_status = None
        started_at = time() if attempts is not None else None
        try:
            result = await asyncio.wait_for(
                provider.predict(client, context, usage, min_confidence=min_confidence, retry_connect=False,
                                 interactive=interactive),
                deadline - start,
            )
            if monotonic() >= deadline:
                result = None
                raise TimeoutError
        except asyncio.CancelledError:
            reason = "cancelled"
            logger.info("classification attempt=%s cancelled=True ms=%.1f attempt_number=%s/%s",
                        provider.source, (monotonic() - start) * 1000, attempt, PROVIDER_ATTEMPTS)
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            reason = "timeout"
            retryable = isinstance(exc, httpx.ConnectTimeout) and provider.source != "jev" and "dialogue_state" in context
        except httpx.HTTPStatusError as exc:
            reason = "provider_error"
            http_status = exc.response.status_code
            retryable = _retryable_status(http_status)
            logger.info("classification provider=%s http_status=%s error_code=%s",
                        provider.source, http_status, _provider_error_code(exc.response))
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            reason = "provider_error"
            retryable = isinstance(exc, httpx.TransportError)
            logger.info("classification provider=%s error_type=%s", provider.source, type(exc).__name__)
        except LowConfidence:
            reason = "low_confidence"
        except (ValueError, KeyError, IndexError, TypeError, RecursionError):
            reason = "invalid_response"
        finally:
            if attempts is not None:
                record = {
                    "provider": provider.source, "model": provider.model, "attempt": attempt,
                    "status": "ok" if result is not None else reason, "winner": False,
                    "elapsed_ms": (monotonic() - start) * 1000, "usage": usage,
                    "http_status": http_status, "started_at": started_at,
                }
                attempts.append(record)
        logger.info("classification attempt=%s success=%s reason=%s ms=%.1f "
                    "prompt_tokens=%s completion_tokens=%s cost=%s attempt_number=%s/%s",
                    provider.source, result is not None, reason, (monotonic() - start) * 1000,
                    usage.get("prompt_tokens"), usage.get("completion_tokens"), usage.get("cost"),
                    attempt, PROVIDER_ATTEMPTS)
        if result is not None:
            return result, reason, record
        delay = CHAT_RETRY_DELAY * 2 ** (attempt - 1)
        if not retryable or attempt == PROVIDER_ATTEMPTS or monotonic() + delay >= deadline:
            break
        await asyncio.sleep(delay)
    return None, reason, None


class FlashBudget:
    """Один таймер на реплику, начиная с первого обращения к DeepSeek."""

    def __init__(self):
        self.expires_at: float | None = None

    def deadline(self, chat_deadline: float) -> float:
        if self.expires_at is None:
            self.expires_at = monotonic() + 4.0
        return min(self.expires_at, chat_deadline)


async def _check_current_focus(client, provider, context, cutoff, attempts):
    start = monotonic()
    started_at = time()
    usage = {}
    status = "cancelled"
    try:
        # Эта подсказка конкурирует со старой трактовкой, но не должна задерживать основной ответ.
        async with asyncio.timeout(min(1.5, max(0, cutoff - start))):
            focus = await provider.current_focus(client, context, usage)
        status = "ok"
        return focus
    except (TimeoutError, httpx.TimeoutException):
        status = "timeout"
    except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError):
        status = "provider_error"
    finally:
        elapsed = (monotonic() - start) * 1000
        if attempts is not None:
            attempts.append({"provider": provider.source, "model": provider.model, "purpose": "context_focus",
                             "attempt": 1, "status": status, "winner": False, "elapsed_ms": elapsed,
                             "usage": usage, "http_status": None, "started_at": started_at})
        logger.info("classification focus=%s ms=%.1f prompt_tokens=%s completion_tokens=%s cost=%s",
                    status, elapsed, usage.get("prompt_tokens"), usage.get("completion_tokens"), usage.get("cost"))
    return None


async def classify(client: httpx.AsyncClient, context: dict, *, deadline: float | None = None,
                   flash_budget: FlashBudget | None = None) -> Classification:
    primary = primary_provider()
    return await classify_with_providers(client, context, primary, fallback_provider(primary),
                                         deadline=deadline, attempts=None, flash_budget=flash_budget, interactive=True)


def handler_reserve(primary: ModelProvider, fallback: ModelProvider | None = None) -> float:
    if fallback is not None and fallback.source == "deepseek":
        return 0.0  # Оставшееся время делят резервная классификация и подготовка ответа.
    if (primary.source == "deepseek" and primary.model in {"deepseek-flash", "deepseek-v4-flash"}
            and not primary.reasoning_effort):
        return FLASH_HANDLER_RESERVE
    return HANDLER_RESERVE


async def classify_with_providers(client: httpx.AsyncClient, context: dict, primary: ModelProvider,
                                  fallback: ModelProvider | None, *, deadline: float | None,
                                  attempts: list[dict] | None, flash_budget: FlashBudget | None = None,
                                  interactive: bool = False) -> Classification:
    """Общий маршрут чата и сравнительного прогона. Deadline включает резерв для обработчика."""
    cutoff = (deadline if deadline is not None else monotonic() + CHAT_TIMEOUT) - handler_reserve(primary, fallback)
    budget = flash_budget or FlashBudget()
    primary_cutoff = budget.deadline(cutoff) if primary.source == "deepseek" else cutoff
    threshold = _min_confidence() if fallback is not None else None
    async with asyncio.TaskGroup() as group:
        focus_check = None
        if interactive and primary.source == "jev" and needs_focus_check(context):
            focus_check = group.create_task(_check_current_focus(client, primary, context, cutoff, attempts))
        first = group.create_task(_predict_with_retries(client, primary, context, primary_cutoff, threshold, attempts,
                                                       interactive))
        pending = {first: primary}
        backup_reason = "none"
        if fallback is not None:
            delay = 2.0 if fallback.source == "deepseek" else FALLBACK_DELAY
            await asyncio.wait([first], timeout=min(delay, max(0, cutoff - monotonic())))
            if not first.done() or first.result()[0] is None:
                backup_reason = first.result()[1] if first.done() else "slow_primary"
                if monotonic() < cutoff:
                    backup_cutoff = budget.deadline(cutoff) if fallback.source == "deepseek" else cutoff
                    backup = group.create_task(_predict_with_retries(client, fallback, context, backup_cutoff, None,
                                                                    attempts, interactive))
                    pending[backup] = fallback

        while pending:
            done, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            # Если обе модели готовы, первым проверяем Jev.
            for task in tuple(pending):
                if task not in done:
                    continue
                provider = pending.pop(task)
                route, reason, record = task.result()
                if route is not None:
                    if record is not None:
                        record["winner"] = True
                    for other in pending:
                        other.cancel()
                    if focus_check is not None:
                        if not focus_check.done() and getattr(route, "dialogue_act", None) in ("new_request", "followup", "correction"):
                            await asyncio.wait([focus_check], timeout=min(0.35, max(0, cutoff - monotonic())))
                        if focus_check.done():
                            route = apply_focus(route, focus_check.result(), context["dialogue_state"])
                        else:
                            focus_check.cancel()
                    logger.info("classification source=%s reason=%s", provider.source,
                                backup_reason if provider is fallback else reason)
                    return route
        if focus_check is not None:
            if focus_check.done() and (clarification := focus_clarification(focus_check.result(), context["dialogue_state"])):
                return clarification
            focus_check.cancel()
    logger.info("classification source=none reason=%s", reason)
    raise ClassificationUnavailable("Нет валидной классификации")


async def classify_messages(messages: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """Разметить сообщения основной моделью и вернуть пары для контрольной сверки."""
    primary = primary_provider()
    slots = asyncio.Semaphore(BATCH_CONCURRENCY)

    async def predict_one(record_id: str, text: str) -> tuple[str, str]:
        context = model_context(text, [])
        if not context["message"]:
            return "0", "clarify"
        async with slots:
            for attempt in range(1, PROVIDER_ATTEMPTS + 1):
                try:
                    route = await asyncio.wait_for(primary.predict(client, context, {}), BATCH_TIMEOUT)
                    return str(route.intent_id), route.decision
                except httpx.HTTPStatusError as error:
                    status = error.response.status_code
                    reason = f"HTTP {status}"
                    retryable = _retryable_status(status)
                except (httpx.TransportError, TimeoutError) as error:
                    reason = type(error).__name__
                    retryable = True
                except (ValueError, KeyError, TypeError, IndexError, httpx.InvalidURL):
                    reason = "неверная конфигурация или некорректный ответ модели"
                    retryable = False
                if not retryable or attempt == PROVIDER_ATTEMPTS:
                    raise RuntimeError(f"{record_id}: {reason}") from None
                await asyncio.sleep(2 ** (attempt - 1))

    async with httpx.AsyncClient(timeout=BATCH_TIMEOUT) as client, asyncio.TaskGroup() as tasks:
        predictions = {
            record_id: tasks.create_task(predict_one(record_id, text))
            for record_id, text in messages.items()
        }
    return {record_id: task.result() for record_id, task in predictions.items()}
