import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import HTTPException
from sentinelstack.ai.llm import MockLLM, OpenAI_LLM, get_llm_provider
from sentinelstack.ai.router import get_insight
from sentinelstack.ai.service import AIService, AIUnavailableError


class TestLLMProviderFactory:
    @pytest.mark.parametrize("env", ["prod", "production", "PRODUCTION", " prod "])
    def test_production_with_api_key_returns_openai(self, env):
        provider = get_llm_provider(env=env, api_key="test-key-value")
        assert isinstance(provider, OpenAI_LLM)

    @pytest.mark.parametrize("env", ["prod", "production"])
    def test_production_without_api_key_returns_none_and_logs_warning(self, env, caplog):
        with caplog.at_level(logging.WARNING):
            assert get_llm_provider(env=env, api_key="") is None
            assert get_llm_provider(env=env, api_key="   ") is None
        assert "unavailable in production" in caplog.text

    @pytest.mark.parametrize("env", ["dev", "development", "test"])
    def test_non_production_without_api_key_returns_mock(self, env):
        assert isinstance(get_llm_provider(env=env, api_key=""), MockLLM)


@pytest.mark.asyncio
class TestAIServiceAvailability:
    async def test_production_without_key_marks_ai_unavailable(self, caplog):
        fake_settings = SimpleNamespace(ENV="production", OPENAI_API_KEY=None)
        with patch("sentinelstack.ai.service.settings", fake_settings):
            with caplog.at_level(logging.WARNING):
                svc = AIService()
        assert svc.is_ai_available is False
        assert svc.llm is None
        assert "OPENAI_API_KEY is not configured" in caplog.text

        with pytest.raises(AIUnavailableError):
            await svc.analyze_recent_traffic(minutes=15)

    async def test_ai_insight_endpoint_returns_503_when_unavailable(self):
        with patch("sentinelstack.ai.router.ai_service.analyze_recent_traffic", side_effect=AIUnavailableError("unavailable")):
            with pytest.raises(HTTPException) as exc_info:
                await get_insight(minutes=15)
        assert exc_info.value.status_code == 503

    async def test_system_status_returns_explicit_unavailable_for_active_incident(self):
        fake_settings = SimpleNamespace(ENV="production", OPENAI_API_KEY=None)
        with patch("sentinelstack.ai.service.settings", fake_settings):
            svc = AIService()

        fake_incident = SimpleNamespace(id=1, severity="critical", description="High error rate")
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = fake_incident
        mock_db = AsyncMock()
        mock_db.execute.return_value = mock_result
        mock_session_cm = AsyncMock()
        mock_session_cm.__aenter__.return_value = mock_db
        mock_session_cm.__aexit__.return_value = False

        with patch("sentinelstack.ai.service.AsyncSessionLocal", return_value=mock_session_cm):
            status_payload = await svc.get_system_status()

        assert status_payload["health"] == "critical"
        assert status_payload["analysis"]["status"] == "unavailable"
