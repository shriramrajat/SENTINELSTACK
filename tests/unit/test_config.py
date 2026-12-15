import os
import subprocess
import sys
import pytest
from pydantic import ValidationError
from sentinelstack.config import Settings, settings as module_settings

_VALID_PROD_KWARGS = {
    "ENV": "production",
    "DATABASE_URL": "postgresql+asyncpg://appuser:real-db-pass-9876@db.internal:5432/sentinel",
    "REDIS_URL": "redis://redis.internal:6379/0",
    "SECRET_KEY": "a" * 64,
}


class TestSettingsValidation:
    def test_development_explicit_env_succeeds(self, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.delenv("SECRET_KEY", raising=False)

        s = Settings(ENV="development", _env_file=None)
        assert s.ENV == "development"
        assert s.is_production is False
        assert "localhost" in s.DATABASE_URL
        assert s.REDIS_URL == "redis://localhost:6379/0"

    def test_test_env_allows_test_defaults(self):
        s = Settings(ENV="test", _env_file=None)
        assert s.ENV == "test"
        assert s.is_production is False

    def test_production_succeeds_with_valid_config(self):
        s = Settings(**_VALID_PROD_KWARGS)
        assert s.is_production is True
        assert s.SECRET_KEY == "a" * 64

    @pytest.mark.parametrize("env_value", ["production", "prod", "PRODUCTION"])
    def test_production_fails_when_required_secrets_missing(self, env_value, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.delenv("SECRET_KEY", raising=False)

        with pytest.raises(ValidationError) as exc_info:
            Settings(ENV=env_value)

        msg = str(exc_info.value)
        assert "SECRET_KEY" in msg
        assert "DATABASE_URL" in msg
        assert "REDIS_URL" in msg

    @pytest.mark.parametrize(
        "bad_secret",
        [
            "",
            "   ",
            "short_key",
            "unsafe-development-secret-key-change-in-prod",
            "dev_secret_key_12345",
            "prod_secret_key_change_me_immediately_987654321",
            "CHANGE_ME_" + "x" * 32,
        ],
    )
    def test_production_rejects_insecure_secret_key(self, bad_secret):
        kwargs = {**_VALID_PROD_KWARGS, "SECRET_KEY": bad_secret}
        with pytest.raises(ValidationError, match="SECRET_KEY"):
            Settings(**kwargs)

    @pytest.mark.parametrize(
        "bad_db",
        [
            "",
            "postgresql+asyncpg://sentinel_user:sentinel_password@localhost:5432/sentinel_db",
            "postgresql+asyncpg://postgres:NewStrongPassword123@db:5432/sentinel_stack",
            "postgresql+asyncpg://user:CHANGE_ME@db:5432/sentinel_stack",
        ],
    )
    def test_production_rejects_insecure_database_url(self, bad_db):
        kwargs = {**_VALID_PROD_KWARGS, "DATABASE_URL": bad_db}
        with pytest.raises(ValidationError, match="DATABASE_URL"):
            Settings(**kwargs)

    @pytest.mark.parametrize(
        "bad_redis",
        [
            "",
            "redis://localhost:6379/0",
            "redis://CHANGE_ME@redis:6379/0",
        ],
    )
    def test_production_rejects_insecure_redis_url(self, bad_redis):
        kwargs = {**_VALID_PROD_KWARGS, "REDIS_URL": bad_redis}
        with pytest.raises(ValidationError, match="REDIS_URL"):
            Settings(**kwargs)

    def test_production_does_not_load_dotenv_file(self, tmp_path, monkeypatch):
        dotenv_file = tmp_path / ".env"
        dotenv_file.write_text(
            "DATABASE_URL=postgresql+asyncpg://u:p@db.internal:5432/db\n"
            "REDIS_URL=redis://redis.internal:6379/0\n"
            f"SECRET_KEY={'b' * 64}\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ENV", "production")
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.delenv("SECRET_KEY", raising=False)

        with pytest.raises(ValidationError):
            Settings()

    def test_missing_env_raises_validation_error(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("ENV", raising=False)
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.delenv("SECRET_KEY", raising=False)

        with pytest.raises(ValidationError, match="ENV"):
            Settings(_env_file=None)

    @pytest.mark.parametrize("bad_env", ["", "   ", "staging"])
    def test_invalid_env_raises_validation_error(self, bad_env):
        with pytest.raises(ValidationError, match="ENV"):
            Settings(ENV=bad_env, _env_file=None)

    def test_settings_evaluated_at_import_time(self):
        assert isinstance(module_settings, Settings)

    def test_env_set_before_import_triggers_production_validation(self):
        env = os.environ.copy()
        env["ENV"] = "production"
        for key in ("DATABASE_URL", "REDIS_URL", "SECRET_KEY"):
            env.pop(key, None)
        proc = subprocess.run(
            [sys.executable, "-c", "import sentinelstack.config"],
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "Invalid production configuration" in proc.stderr

    def test_runtime_mutation_of_env_is_blocked(self):
        s = Settings(ENV="development", _env_file=None)
        with pytest.raises(ValidationError):
            s.ENV = "production"
