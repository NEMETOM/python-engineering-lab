import importlib
from pathlib import Path
from unittest.mock import patch

import pytest

from reporting_service import config


class TestLoadReferenceData:
    def test_explicit_path_wins(self, tmp_path):
        path = tmp_path / "ref.yaml"
        path.write_text("participants: {}\ninstruments: {X: {}}\n")
        assert config.load_reference_data(path)["instruments"] == {"X": {}}

    def test_env_var_path(self, tmp_path, monkeypatch):
        path = tmp_path / "ref.yaml"
        path.write_text("instruments: {}\n")
        monkeypatch.setenv("REPORTING_REFERENCE_DATA_PATH", str(path))
        assert config.load_reference_data() == {"instruments": {}}

    def test_docker_path_used_when_present(self, tmp_path, monkeypatch):
        monkeypatch.delenv("REPORTING_REFERENCE_DATA_PATH", raising=False)
        path = tmp_path / "ref.yaml"
        path.write_text("instruments: {D: {}}\n")
        with patch.object(config, "_DOCKER_DEFAULT", path):
            assert "D" in config.load_reference_data()["instruments"]

    def test_falls_back_to_source_tree_file(self, monkeypatch):
        monkeypatch.delenv("REPORTING_REFERENCE_DATA_PATH", raising=False)
        with patch.object(config, "_DOCKER_DEFAULT", Path("/nonexistent")):
            data = config.load_reference_data()
        assert {"AAPL", "MSFT", "EURUSD"} <= set(data["instruments"])


class TestDefaults:
    def test_deadline_is_one_minute(self):
        assert config.PUBLICATION_DEADLINE_SECONDS == 60

    def test_topic_and_group(self):
        assert (config.INPUT_TOPIC, config.GROUP_ID) == ("trades", "reporting-service")


class TestReferenceDataErrors:
    # Regression: an empty file loaded as None (a list as a list) and only
    # failed later, inside ReportEnricher, with an obscure AttributeError.
    @pytest.mark.parametrize(
        ("content", "kind"),
        [("", "NoneType"), ("- a\n- b\n", "list"), ("just text\n", "str")],
        ids=["empty", "list", "scalar"],
    )
    def test_non_mapping_file_is_rejected_with_a_clear_error(
        self, tmp_path, content, kind
    ):
        path = tmp_path / "ref.yaml"
        path.write_text(content)

        with pytest.raises(TypeError, match=f"must be a mapping.*got {kind}"):
            config.load_reference_data(path)

    def test_missing_file_fails_loudly(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            config.load_reference_data(tmp_path / "nope.yaml")


class TestBadEnv:
    @pytest.mark.parametrize(
        ("var", "value"),
        [
            ("REPORTING_DEADLINE_SECONDS", "1m"),
            ("REPORTING_METRICS_PORT", "80a"),
            ("REPORTING_DB_RETRY_MAX_BACKOFF", "thirty"),
            ("PUBLIC_FEED_DELAY_SECONDS", "15min"),
        ],
    )
    def test_unparseable_setting_fails_at_import(self, monkeypatch, var, value):
        # A typo must stop the service at startup, never run it with a
        # deadline or delay the operator didn't choose.
        with monkeypatch.context() as m:
            m.setenv(var, value)
            with pytest.raises(ValueError, match=value):
                importlib.reload(config)
        importlib.reload(config)  # restore defaults for later tests
